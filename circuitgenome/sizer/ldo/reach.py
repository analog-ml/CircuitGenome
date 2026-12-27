"""The error amplifier at DC, settled on the I–V table: how high a
resistor load can lift its output, where the closed loop holds ``vout``,
and down to what supply.

A resistor load turns current into voltage: the error amplifier's output can
rise only as far as the current its input pair steers into the load allows.
The rules give that current as the tail's, but the tail delivers it only
with room to spare.  When the pair steers its current to one side, the
pair's ``Vgs`` grows and the tail node moves: a current-source tail is left
with less than its saturation voltage, a resistor tail with less voltage
across it.  On sky130, at a 0.9 V reference and a 1.8 V supply, such an
error amplifier lifts the pass gate to 1.05 V of the 1.28 V that turns the
pass device down at light load, and the output rises out of regulation
(#476).

:func:`resistor_load_reach` finds the highest level the output settles at
from the error amplifier's own devices: it holds the supply, ``vref`` and
the bias pin, sweeps the feedback input from ground to the most the divider
can hand it, ``β·vdd``, and settles the circuit at each step on the I–V
table (:class:`~circuitgenome.sizer.network.transient.Network`).  The pass
device, the divider and any compensation network are left out: at DC the
pass gate draws no current, ``fb`` is held, and a compensation capacitor
passes none.

:func:`output_error` asks the same circuit where the closed loop settles
(#482).  The error amplifier's output rests at some level when its inputs are
equal; when the pass gate needs another, the inputs must part by that
difference over the first stage's gain, and the divider scales it up at the
output.  A resistor load's gain is a few, so the output can sit 10 % off its
target.  The function halves the feedback range until the settled pass gate
sits at its level for the load: that ``fb``, over the divider's ratio, is
the output's DC level.

:func:`dropout` repeats it at lower supplies (#483), with the pass gate's
level read from the I–V table at the pass device's own ``Vds``, and halves
the supply range to find where the output leaves its 1 % band, as the
bench does.  The band can break either way: the pass device runs out of
drive and the output falls, or the error amplifier runs out of headroom on
its falling rail and the output rises.
"""
from __future__ import annotations

from collections.abc import Callable

import numpy as np

from circuitgenome.synthesizer.models import SynthesizedCircuit

from ..devices.iv_table import load_iv_table
from ..models import TechParams, TransistorSizing
from ..network.transient import Network
from .buffer import EA_OUTPUT
from .loop import FB, GATE, VREF
from .models import LdoSpec
from .pass_device import pass_device
from .verify import DROPOUT_DROP

#: How many feedback levels the sweep settles the error amplifier at.
FB_POINTS = 25
#: How many times :func:`_closed_loop_output` halves the feedback range: to
#: about 10 µV of a 2.2 V range.
HALVINGS = 18
#: How many times :func:`dropout` halves the supply range: to about 6 mV of
#: the benchmark's 1.5 V.
SUPPLY_HALVINGS = 8
#: The least headroom :func:`dropout` tries, in V above the output.
SUPPLY_FLOOR_V = 5e-3
#: The first time step of a settling, in s, how much each step grows it,
#: the longest step, and the most steps a settling takes.
STEP_S, STEP_GROWTH, STEP_MAX_S, MAX_STEPS = 1e-9, 1.5, 1.0, 300
#: How far, in V, no node may move in a step for the circuit to have settled.
SETTLED_V = 1e-7
#: The most a node may move in one step, in V.  A step is a linearised
#: solve; on a stack of cascodes a long one overshoots far past the rails,
#: and the limit lets it walk there instead.
STEP_LIMIT_V = 0.1
#: How far past a rail, in V, a settled level counts as unphysical: the
#: settling has not found the circuit's state.
RAIL_SLACK_V = 0.05


def _settle(network: Network, driven: np.ndarray, start: np.ndarray,
            top_v: float) -> np.ndarray | None:
    """Step the network until no node moves any more.

    :param network: the circuit.
    :param driven: the driven nets' levels in V, held throughout.
    :param start: the nodes' levels to start from, in V.
    :param top_v: the upper rail in V; the lower is 0 V.
    :returns: the nodes' settled levels in V; ``None`` when they do not
        settle within :data:`MAX_STEPS`, or settle past a rail.
    """
    x, step_s = start.copy(), STEP_S
    for _ in range(MAX_STEPS):
        move = np.clip(network.step(x, driven, driven, step_s).x - x,
                       -STEP_LIMIT_V, STEP_LIMIT_V)
        x, step_s = x + move, min(step_s * STEP_GROWTH, STEP_MAX_S)
        if float(np.max(np.abs(move))) < SETTLED_V:
            inside = (x > -RAIL_SLACK_V) & (x < top_v + RAIL_SLACK_V)
            return x if bool(np.all(inside)) else None
    return None


def resistor_load_reach(circuit: SynthesizedCircuit,
                        transistors: dict[str, TransistorSizing],
                        resistors: dict[str, float], spec: LdoSpec,
                        tech: TechParams) -> float | None:
    """The highest level a resistor-loaded error amplifier settles its output
    at, in front of a PMOS pass device.

    :param circuit: the LDO circuit.
    :param transistors: every MOSFET's sizing.
    :param resistors: every resistor's value in Ω by ref.
    :param spec: the LDO spec.
    :param tech: the technology; it needs an I–V table.
    :returns: the level in V; ``None`` when the check does not apply: no
        I–V table, an NMOS pass device (its output follows the gate, which
        a held ``fb`` would ignore), an output with no load resistor on it,
        or a circuit that settles at no feedback level (:func:`_settle`).
    """
    pass_dev = pass_device(circuit)
    devices = [d for _, d in circuit.devices]
    output = EA_OUTPUT if any(EA_OUTPUT in d.terminals.values() for d in devices) else GATE
    has_load_resistor = any(d.type == "resistor" and d.ref.endswith("_load")
                            and output in d.terminals.values() for d in devices)
    if not getattr(tech, "iv_table", None) or pass_dev.type != "pmos" or not has_load_resistor:
        return None
    network, levels_at = _error_amp_network(circuit, transistors, resistors, tech,
                                            spec.ea_vdd, spec.vdd, spec.vref)
    start, levels = np.full(network.n_nodes, spec.ea_vdd / 2), []
    for fb in np.linspace(0.0, spec.feedback_ratio * spec.vdd, FB_POINTS):
        x = _settle(network, levels_at(fb), start, spec.ea_vdd)
        if x is not None:
            start = x
            levels.append(float(x[network.nodes.index(output)]))
    return max(levels) if levels else None


def output_error(circuit: SynthesizedCircuit, transistors: dict[str, TransistorSizing],
                 resistors: dict[str, float], spec: LdoSpec, tech: TechParams,
                 gate_levels: list[float]) -> float | None:
    """How far the closed loop holds ``vout`` from its target at DC, the
    worse of the loads.

    :param circuit: the LDO circuit.
    :param transistors: every MOSFET's sizing.
    :param resistors: every resistor's value in Ω by ref.
    :param spec: the LDO spec.
    :param tech: the technology; it needs an I–V table.
    :param gate_levels: the pass gate's level at each load, in V
        (:func:`~.error_amp.gate_level`).
    :returns: ``max |vout − spec.vout|`` in V; ``None`` when the technology
        has no I–V table, or at some load the circuit does not settle
        (:func:`_settle`) or no feedback level brings the gate to its level.
    """
    if not getattr(tech, "iv_table", None):
        return None
    network, levels_at = _error_amp_network(circuit, transistors, resistors, tech,
                                            spec.ea_vdd, spec.vdd, spec.vref)
    errors = []
    for gate in gate_levels:
        found = _closed_loop_output(network, levels_at, gate, spec.ea_vdd, spec.vdd,
                                    spec.feedback_ratio)
        if found is None:
            return None
        errors.append(abs(found[0] - spec.vout))
    return max(errors)


def dropout(circuit: SynthesizedCircuit, transistors: dict[str, TransistorSizing],
            resistors: dict[str, float], spec: LdoSpec, tech: TechParams,
            gate_at: Callable[[float, float], float]) -> float | None:
    """The dropout at ``iload_max``, as the bench reads it: ``vin − vout``
    at the lowest supply at which the closed loop still holds ``vout``
    within :data:`~.verify.DROPOUT_DROP` of its level at ``vdd``.

    The supply the pass device draws from is lowered, and the error
    amplifier's rail with it unless the LDO gives the pass device an input
    supply of its own (``vin``).  Two things end the regulation: the pass
    gate's level moves past what the error amplifier can reach, and the
    output falls; or the error amplifier runs out of headroom on its
    falling rail, and the output rises (#483).

    The loop holds the output in its band at a supply when the pass gate's
    level lies between the gate levels the error amplifier settles at with
    ``fb`` at the band's two edges: the gate moves one way with ``fb``.  So
    each supply takes two settlings, and the supply range is halved
    :data:`SUPPLY_HALVINGS` times.  Past that supply the pass gate is at its
    limit and the output follows the supply down, or the error amplifier has
    given up and it rises, so the bench finds it leaving the band about as
    far below that supply as it sat below it: the dropout is that supply
    less the output's level at ``vdd``.

    :param circuit: the LDO circuit.
    :param transistors: every MOSFET's sizing.
    :param resistors: every resistor's value in Ω by ref.
    :param spec: the LDO spec.
    :param tech: the technology; it needs an I–V table.
    :param gate_at: ``gate_at(vin, vout)`` is the pass gate's level, in V,
        that carries ``iload_max`` from supply ``vin`` into output ``vout``.
    :returns: the dropout in V; ``None`` when the technology has no I–V
        table or the loop does not settle at ``vdd``
        (:func:`_closed_loop_output`).
    """
    if not getattr(tech, "iv_table", None):
        return None
    own_input = any("vin" in d.terminals.values() for _, d in circuit.devices)

    def network_at(vin: float):
        """The error amplifier as a network to settle, with the pass
        device's supply at ``vin``.

        :param vin: the supply the pass device draws from, in V.
        :returns: ``(network, levels_at, rail)``: the first two as
            :func:`_error_amp_network` returns them, and the error
            amplifier's rail in V: its own supply when the LDO has a ``vin``
            net, else ``vin``.
        """
        rail =spec.ea_vdd if own_input else vin
        return (*_error_amp_network(circuit, transistors, resistors, tech, rail, vin,
                                    spec.vref), rail)

    network, levels_at, rail = network_at(spec.vdd)
    found = _closed_loop_output(network, levels_at, gate_at(spec.vdd, spec.vout), rail,
                                spec.vdd, spec.feedback_ratio)
    if found is None:
        return None
    nominal, settled = found
    band = DROPOUT_DROP * nominal
    edges = (spec.feedback_ratio * (nominal - band), spec.feedback_ratio * (nominal + band))

    starts = [settled, settled]

    def misses(vin: float) -> tuple[float, float] | None:
        """How far the settled gate sits from its level, with ``fb`` at the
        band's lower and upper edge, each settling from where the last one
        at that edge ended; ``None`` when either does not settle.

        :param vin: the supply the pass device draws from, in V.
        :returns: ``(miss at the lower edge, miss at the upper edge)`` in V,
            each the settled gate's level less the level that carries
            ``iload_max``; ``None`` when either does not settle.
        """
        network, levels_at, rail = network_at(vin)
        gate, node, found = gate_at(vin, nominal), network.nodes.index(GATE), []
        for k, fb in enumerate(edges):
            x = _settle(network, levels_at(fb), starts[k], rail)
            if x is None:
                return None
            starts[k] = x
            found.append(float(x[node]) - gate)
        return found[0], found[1]

    def held(miss: tuple[float, float] | None) -> bool:
        """Whether the loop holds the output in its band at a supply: the
        pass gate's level lies between the two the error amplifier settles
        at.

        :param miss: what ``misses`` read at that supply.
        :returns: ``True`` when both settled and the two misses do not have
            the same sign.
        """
        return miss is not None and miss[0] * miss[1] <= 0

    low, high = nominal + SUPPLY_FLOOR_V, spec.vdd
    if not held(misses(high)):
        return None
    if held(misses(low)):
        return low - nominal
    for _ in range(SUPPLY_HALVINGS):
        middle = 0.5 * (low + high)
        if held(misses(middle)):
            high = middle
        else:
            low = middle
    return high - nominal


def _closed_loop_output(network: Network, levels_at: Callable[[float], np.ndarray],
                        gate: float, top_v: float, vin: float,
                        feedback_ratio: float) -> tuple[float, np.ndarray] | None:
    """The output's DC level at which the error amplifier holds the pass gate
    at ``gate``: the feedback level that settles the gate there, halved down
    to within :data:`HALVINGS`, over the divider's ratio.

    :param network: the error amplifier (:func:`_error_amp_network`).
    :param levels_at: its driven nets' levels for a feedback level.
    :param gate: the pass gate's level in V.
    :param top_v: the upper rail in V.
    :param vin: the supply the divider's output can reach at most, in V.
    :param feedback_ratio: the divider's ratio.
    :returns: the output's level in V and the nodes' settled levels there;
        ``None`` when the circuit does not settle (:func:`_settle`) or no
        feedback level brings the gate there.
    """
    node = network.nodes.index(GATE)

    def settled_gate(fb: float, start: np.ndarray) -> tuple[float | None, np.ndarray]:
        """The level the pass gate settles at for one feedback level.

        :param fb: the feedback input's level in V.
        :param start: the nodes' levels to start the settling from, in V.
        :returns: ``(gate level in V, the nodes' settled levels in V)``;
            ``(None, start)`` when the circuit does not settle.
        """
        x =_settle(network, levels_at(fb), start, top_v)
        return (None, start) if x is None else (float(x[node]), x)

    start = np.full(network.n_nodes, top_v / 2)
    low, high = 0.0, feedback_ratio * vin
    (at_low, x_low), (at_high, _) = settled_gate(low, start), settled_gate(high, start)
    if at_low is None or at_high is None or (at_low - gate) * (at_high - gate) > 0:
        return None
    for _ in range(HALVINGS):
        middle = 0.5 * (low + high)
        at_middle, x = settled_gate(middle, x_low)
        if at_middle is None:
            return None
        if (at_middle - gate) * (at_low - gate) > 0:
            low, at_low, x_low = middle, at_middle, x
        else:
            high = middle
    return 0.5 * (low + high) / feedback_ratio, x_low


def _error_amp_network(circuit, transistors, resistors, tech, ea_vdd, vin, vref):
    """The LDO's error amplifier, and any buffer, as a network to settle:
    every device but the pass device, the divider and the compensation, with
    the supplies, ``vref``, the bias pin, ``fb`` and any ``vin`` driven.

    :param circuit: the LDO circuit.
    :param transistors: every MOSFET's sizing.
    :param resistors: every resistor's value in Ω by ref.
    :param tech: the technology, with an I–V table.
    :param ea_vdd: the error amplifier's rail in V.
    :param vin: the pass device's supply in V.
    :param vref: the reference in V.
    :returns: ``(network, levels_at)``: ``levels_at(fb)`` gives the driven
        nets' levels in V with the feedback input at ``fb``.
    """
    pass_ref = pass_device(circuit).ref
    kept = [(ref, d) for ref, d in circuit.devices
            if ref != pass_ref and not ref.endswith(("_feedback_network", "_compensation"))
            and d.type in ("nmos", "pmos", "resistor")]
    nets = {net for _, d in kept for net in d.terminals.values()}
    reference = next(s for ref, s in transistors.items() if ref.startswith("mnref"))
    held = {"vdd!": ea_vdd, "gnd!": 0.0, VREF: vref, "ibias": abs(reference.vgs_v), "vin": vin}
    driven = [net for net in ("vdd!", "gnd!", VREF, "ibias", FB, "vin")
              if net in nets or net in ("vdd!", "gnd!")]
    network = Network(kept, transistors, resistors, tech, load_iv_table(tech.iv_table), driven, {})
    return network, lambda fb: np.array([{**held, FB: fb}[net] for net in driven])
