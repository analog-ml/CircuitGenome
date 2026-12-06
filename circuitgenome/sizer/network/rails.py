"""The supply rails: which nets they are, and the level each sits at.

Rails are AC ground: a small wiggle cannot move a fixed supply, so every walk
over a sized circuit stops at one.  Which nets are rails (:data:`RAILS`) and
what voltage each sits at (:func:`rail_level`) are one fact about the
synthesizer's net names, kept here for every circuit type.
"""
from __future__ import annotations

#: Supply-rail net names (AC grounds for output-resistance walks).
RAILS = frozenset({"vdd!", "vss!", "gnd!", "0"})


def rail_level(net: str, vdd: float, vss: float) -> float:
    """DC level of supply net ``net``.

    Any net other than ``vdd!`` maps to ``vss``. Correct while every spec is
    single-supply (``vss = 0.0``, so ``gnd! = 0 V``); a dual-supply spec would
    need ``gnd!``/``"0"`` handled separately.

    :param net: a rail net, e.g. ``"vdd!"``.
    :param vdd: the positive supply in V.
    :param vss: the negative supply in V.
    :returns: the level in V.
    """
    return vdd if net == "vdd!" else vss
