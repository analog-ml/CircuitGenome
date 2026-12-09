"""The sources every testbench starts from: the supply and the bias current.

A sized circuit is measured with its supply on net ``vdd`` and its external
bias current on net ``ibias``.  :func:`supply_and_bias` writes those two
sources, and :func:`iref_sink` reads from the circuit which way the bias
current must flow.  Both hold for any circuit type.
"""
from __future__ import annotations


def iref_sink(dut_lines) -> bool:
    """True when the external bias source must pull current *out of* ``ibias``.

    The DUT's reference is the diode-connected MOSFET on the ``ibias`` net
    (``d == g == ibias``).  With its source at ``gnd!`` (NMOS reference, e.g.
    ``diode_connected_mosfet_bias``) the diode sinks an *injected* current;
    with its source at ``vdd!`` (PMOS reference, e.g. ``magic_battery_bias``
    or ``resistor_bias``) the diode conducts from the supply *out of* the pin,
    so the external source must sink the current to ground — injecting instead
    floats the pin above VDD and leaves the whole bias generator dead.

    Works on raw and PDK-rewritten device lines alike (both keep the
    ``ref d g s b model`` token order).  No reference diode, or conflicting
    diodes on both rails, falls back to inject (the historical behavior).

    :param dut_lines: the device-under-test's lines.
    :returns: ``True`` to pull the current out of the pin, ``False`` to
        inject it.
    """
    rails = set()
    for line in dut_lines:
        tok = line.split()
        if len(tok) >= 6 and tok[1].lower() == tok[2].lower() == "ibias":
            s = tok[3].lower()
            if "vdd" in s:
                rails.add("vdd")
            elif "gnd" in s or s in ("0", "vss!"):
                rails.add("gnd")
    return rails == {"vdd"}


def supply_and_bias(vdd: float, ibias: float, sup_ac: bool = False,
                    sink: bool = False) -> str:
    """Supply + bias-current sources; ``sup_ac`` rides 1 V AC on VDD (PSRR).

    ``sink`` pulls the reference current out of the ``ibias`` pin instead of
    injecting it — required by PMOS-referenced bias generators (see
    :func:`iref_sink`).

    :param vdd: the supply in V, on net ``vdd``.
    :param ibias: the reference current in A, on net ``ibias``.
    :param sup_ac: ride a 1 V AC stimulus on the supply.
    :param sink: pull the reference current out of the pin.
    :returns: the two source lines.
    """
    iref = (f"Iref ibias 0 dc {ibias}" if sink       # pull out of the pin
            else f"Iref 0 ibias dc {ibias}")         # inject into the pin
    return (
        f"Vsup vdd 0 dc {vdd}{' ac 1' if sup_ac else ''}\n"
        f"{iref}\n"
    )
