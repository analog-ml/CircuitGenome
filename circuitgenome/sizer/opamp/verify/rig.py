"""Shared testbench rig: port classification, supplies, DUT instantiation.

Every measurement wraps the same sized DUT block in a small rig; the helpers
here remove the per-testbench boilerplate: the record every bench is handed
(:class:`Bench`), the port→net map for a chosen input polarity
(:func:`_fb_netmap`), and full-deck assembly (:func:`_deck`), which also
hangs the spec load capacitance on every output.  The
input polarity — which of (in1, in2) is the non-inverting input — is detected
once by the AC testbench (via the DC-settle check) and reused by the slew,
swing, CMRR and PSRR benches.

The bias-current source direction is not fixed: it follows the DUT's ``ibias``
reference-diode orientation (:func:`~circuitgenome.sizer.spice.rig.iref_sink`),
because an NMOS-referenced bias generator needs the reference current pushed
*into* the pin while a PMOS-referenced one needs it pulled *out*.

The feedback networks the benches share are here too (all AC-coupled through
huge L/C so the loop only sets the DC operating point):

* **SE loop** (power/AC/CMRR/PSRR): ``Lfb`` closes out→inn at DC, ``Cfb``
  AC-grounds the inverting input to the ``cm`` node.
* **FD loop** (AC): inputs resistor-anchored at Vcm, the CMFB owns the output
  CM (:func:`_loop_fb`).
* **FD gain −1** (slew/swing): behavioural sources feed back only the
  differential output, pinning the input CM at Vcm (:func:`_fd_inverting_fb`).

The single-ended large-signal rigs are one line each and are written in
their own bench: a unity buffer (out→inn direct) in :mod:`~.benches.slew`,
an inverting resistor network in :mod:`~.benches.swing`.  The FD servo of the
CMRR/PSRR benches is used by them alone and lives with them
(:func:`~.rejection._fd_servo_fb`).
"""
from __future__ import annotations

from dataclasses import dataclass

from ...spice.rig import iref_sink, supply_and_bias
from ..bench_limits import LOOP_C_F, LOOP_L_H

# Both input-polarity assignments: (non-inverting, inverting).
_POLARITIES = (("in1", "in2"), ("in2", "in1"))


class _Topo:
    def __init__(self, ports: list[str]):
        """Read off the ports what kind of amplifier the DUT is: fully
        differential when it has both ``outp`` and ``outn``, and whether it
        takes an output common-mode reference (``vcm_ref``).

        :param ports: the DUT subcircuit's ports, in subcircuit order.
        """
        self.ports = ports
        self.fd = "outp" in ports and "outn" in ports
        self.out = ["outp", "outn"] if self.fd else ["out"]
        self.has_vcm = "vcm_ref" in ports


@dataclass(frozen=True)
class Bench:
    """What every measurement shares: the device under test and the
    conditions the spec puts it in.

    :param name: the DUT subcircuit's name.
    :param ports: its ports, in subcircuit order.
    :param body_dut: the DUT block: the model cards and the sized subcircuit.
    :param topo: which port is which (:class:`_Topo`).
    :param vdd: supply voltage in V.
    :param ibias: reference bias current in A.
    :param cl: load capacitance on each output, in F.
    :param vcm: input common mode in V.
    """
    name: str
    ports: list[str]
    body_dut: str
    topo: _Topo
    vdd: float
    ibias: float
    cl: float
    vcm: float


def _xline(name: str, ports: list[str], netmap: dict) -> str:
    """X-instance wiring DUT ports to testbench nets via ``netmap``.

    :param name: the DUT subcircuit's name.
    :param ports: its ports, in subcircuit order.
    :param netmap: DUT port -> the testbench net it connects to.
    :returns: the ``Xdut`` instance line, without a line ending.
    """
    nodes = " ".join(netmap[p] for p in ports)
    return f"Xdut {nodes} {name}"


def _fb_netmap(topo: _Topo, inp: str, inn: str) -> dict:
    """Port→net map for a feedback testbench with the given input polarity.

    :param topo: which port is which (:class:`_Topo`).
    :param inp: the DUT input port taken as the non-inverting one, ``"in1"``
        or ``"in2"``.
    :param inn: the other input port, taken as the inverting one.
    :returns: DUT port -> testbench net: the supply, ground and bias pins,
        the two inputs on ``inp``/``inn``, and the output(s); a
        fully-differential DUT's ``vcm_ref`` goes to ``ocm``.
    """
    netmap = {"ibias": "ibias", "vdd!": "vdd", "gnd!": "0",
              inp: "inp", inn: "inn"}
    if topo.fd:
        netmap["outp"], netmap["outn"] = "outp", "outn"
        netmap["vcm_ref"] = "ocm"
    else:
        netmap["out"] = "out"
    return netmap


def _deck(bench: Bench, fb: str, netmap: dict, control: str,
          sup_ac: bool = False) -> str:
    """Assemble a full ngspice deck: DUT + supplies + load + testbench ``fb``
    + control.

    The bias-current direction adapts to the DUT block's reference diode
    (:func:`~circuitgenome.sizer.spice.rig.iref_sink`).  Every DUT output
    carries the load capacitance ``cl`` (F) to ground — both outputs of a fully-differential DUT — because that is
    the amplifier ``evaluate_metrics`` predicts: ``cl`` *is* a single stage's
    compensation, and a Miller stage's output pole sits on it (issue #222).

    :param bench: the device under test and the conditions the spec puts it
        in.
    :param fb: the testbench's own lines -- its feedback network and its
        sources -- each ending in a line break.
    :param netmap: DUT port -> the testbench net it connects to.
    :param control: the commands of the deck's ``.control`` block.
    :param sup_ac: ride a 1 V AC stimulus on the supply (the PSRR bench).
    :returns: the deck's text, ready for ngspice.
    """
    name, ports, body_dut = bench.name, bench.ports, bench.body_dut
    loads = "".join(f"Cload_{o} {netmap[o]} 0 {bench.cl}\n"
                    for o in _Topo(ports).out)
    return (body_dut.replace("__PORTS__", " ".join(ports))
            + supply_and_bias(bench.vdd, bench.ibias, sup_ac,
                              sink=iref_sink(body_dut.splitlines()))
            + loads + fb + _xline(name, ports, netmap) + "\n"
            + f".control\n{control}\n.endc\n.end\n")


# Feedback L must be AC-OPEN even at the lowest sweep frequency (1 mHz):
# ωL = 2π·1e-3·1e12 ≈ 6e9 Ω. C is an AC-short that grounds/couples at AC.
_LH, _CH = LOOP_L_H, LOOP_C_F
_RH = "1e9"   # FD input-anchor resistors (zero DC drop into MOS gates)


def _pols(polarity):
    """Polarities to try, the AC-detected one first.

    The AC polarity is only a **hint**: ngspice's ``.op`` also converges on the
    *unstable* equilibrium of a positive-feedback loop, so the AC bench cannot
    always tell the two assignments apart (their small-signal magnitudes are
    symmetric for a differential pair).  The large-signal benches keep their
    own validity check and fall back to the other polarity when the hint rails.

    :param polarity: the ``(non-inverting, inverting)`` input ports the AC
        bench detected, or ``None`` when it detected none.
    :returns: the ``(non-inverting, inverting)`` pairs to try, in order: the
        hint first, then the other assignment.
    """
    if polarity is None:
        return _POLARITIES
    return (polarity, *(p for p in _POLARITIES if p != polarity))


def _loop_fb(topo, vcm, drive: str) -> tuple[str, str]:
    """The DC-bias network + output expression, with ``drive`` lines.

    SE: ``Lfb`` (DC feedback) + ``Cfb`` (AC ground to ``cm``).  FD (issue
    #165): inputs DC-anchored at Vcm through 1 GΩ resistors (no DC drop
    into a gate) with the CMFB owning the output CM — the standard FD bench.  The
    old cross-feedback ties (``outp``→``inn``/``outn``→``inp``) were a
    pre-#165 crutch that invented an output CM for unregulated circuits;
    against a real CM loop they form a bistable DC network whose degenerate
    all-off solution ngspice picks at tight headroom (sky130: healthy
    circuits measured −79 dB), and they made the FD DC sanity check vacuous
    (ties force ``outp == outn``).  With free outputs that check is
    meaningful again.

    :param topo: which port is which (:class:`_Topo`).
    :param vcm: the input common mode in V; a fully-differential DUT's
        ``vcm_ref`` is held there too.
    :param drive: the SPICE lines of the bench's own stimulus source, added
        after the network's.
    :returns: ``(fb, outexpr)``: the network's lines, and the ngspice
        expression of the output: ``v(out)``, or ``v(outp)-v(outn)`` fully
        differential.
    """
    if topo.fd:
        # Resistor anchors, not inductors: L anchors + the 0 V differential
        # drive would form a singular L–V loop (two DC shorts plus a source),
        # which ngspice regularizes into garbage bias.  MOS gates draw no DC
        # current, so the R drop is zero and the inputs sit exactly at Vcm.
        fb = (f"Vocm ocm 0 {vcm}\nVicm icm 0 {vcm}\n"
              f"R1 icm inp {_RH}\nR2 icm inn {_RH}\n" + drive)
        return fb, "v(outp)-v(outn)"
    fb = (f"Vcm cm 0 {vcm}\n"
          f"Lfb out inn {_LH}\nCfb inn cm {_CH}\n" + drive)
    return fb, "v(out)"


def _fd_inverting_fb(vcm, drive: str) -> str:
    """FD inverting gain −1 feedback around the DUT (the swing/slew rig).

    Ideal behavioural sources close the loop on the **differential** signal
    only: each input sits at ``Vcm ± (v(vd) + v(outp) − v(outn))/4`` — the
    summing-node voltages of a resistive −1 network (β = ½), so
    ``v(outp) − v(outn) → −v(vd)`` while the CMFB holds the output CM at
    ``ocm``.  The input CM stays pinned at Vcm, so the rig measures
    **output** limits, never ICMR (the FD twin of :func:`~.swing._measure_swing`'s
    inverting sweep, issue #126).  A real resistor network would instead tie
    the input CM to the output CM: an output pair stuck at a rail drags the
    inputs out of range, which turns the pair off and holds the outputs there
    — a latched operating point ngspice finds (issue #208).  The sources also
    draw no current, so the outputs carry only ``cl``.  ``drive`` must define
    the differential source node ``vd``.

    :param vcm: the level in V the input common mode is pinned at and
        ``vcm_ref`` is held at.
    :param drive: the SPICE lines of the source that sets ``v(vd)``, the
        differential output the rig asks for.
    :returns: the rig's lines: the ``vcm_ref`` source, ``drive`` and the two
        behavioural input sources.
    """
    fb = "(v(vd)+v(outp)-v(outn))/4"
    return (f"Vocm ocm 0 {vcm}\n" + drive
            + f"Binn inn 0 v={vcm}+{fb}\nBinp inp 0 v={vcm}-{fb}\n")
