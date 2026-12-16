"""A sized charge pump's currents, with its switches held.

The pump's direct-current metrics all come from one question: with UP and
DOWN each held on or off and the output held at a voltage, what current does
the pump push into the output, and what does it draw from the supply?

:class:`HeldPump` answers it from the I–V table.  It hands the whole sized
circuit to the time-stepping network
(:class:`~circuitgenome.sizer.network.transient.Network`), holds the supply,
the two logic inputs and the output, and lets the other nodes settle.  Every
transistor then carries the current the table gives it at its own gate and
drain voltages, so the reading includes what a closed-form mirror ratio
leaves out: the tilt of a plain mirror's current with the output voltage, the
drop across a switch, and the small errors the bias generator's own mirrors
add.

The reference current has no source in that network, which knows only
voltages.  The ``ibias`` net is held instead at the gate voltage the
reference device needs to carry ``ibias``, read from the same table.

:func:`current_readings` sweeps the output over the spec's range, and
:func:`current_error` and :func:`current_mismatch` turn the two currents into
the metrics.  The ngspice bench reads its own sweep with the same two
functions.
"""
from __future__ import annotations

import numpy as np

from circuitgenome.synthesizer.models import SynthesizedCircuit

from ..devices.iv_table import IvTable
from ..models import TechParams, TransistorSizing
from ..network.transient import Network, Step
from .models import ChargePumpSpec

#: The nets a held pump's bench holds: the supply and ground first, as the
#: network asks, then the two logic inputs, the output and the reference.
DRIVEN = ("vdd!", "gnd!", "upb", "dn", "out", "ibias")
#: The bias generator's reference device, a diode on the ``ibias`` net.
MASTER_REF = "mnref_bias_gen"
#: How many output voltages the currents are read at, from ``vout_min`` to
#: ``vout_max``.
OUTPUT_LEVELS = 11
#: Settling: the first time step in s, how much longer each next one is, and
#: how many are taken.  The steps grow from far below the circuit's time
#: constants to far above them, so the last ones leave the nodes at rest.
FIRST_STEP_S, STEP_GROWTH, SETTLE_STEPS = 1e-11, 1.4, 90
#: Rounds of a diode's gate voltage: each reads the table at the drain
#: voltage the round before found.
_DIODE_ROUNDS = 6


def output_levels(spec: ChargePumpSpec) -> np.ndarray:
    """The output voltages a pump's currents are read at.

    :param spec: the charge pump spec.
    :returns: :data:`OUTPUT_LEVELS` voltages in V, evenly spaced from
        ``vout_min`` to ``vout_max``; the middle one is ``vout_mid``.
    """
    return np.linspace(spec.vout_min, spec.vout_max, OUTPUT_LEVELS)


def diode_vgs(iv: IvTable, dtype: str, sizing: TransistorSizing, ids_a: float) -> float:
    """The gate voltage of a diode-connected transistor carrying a current.

    Its drain is on its gate, so the two voltages are one.

    :param iv: the technology's I–V table.
    :param dtype: ``"nmos"`` or ``"pmos"``.
    :param sizing: the transistor's sizing.
    :param ids_a: the current it carries, in A.
    :returns: ``|Vgs|`` in V.
    """
    vgs = float(iv.vgs_axis[-1]) / 2.0
    for _ in range(_DIODE_ROUNDS):
        vgs = iv.vgs_for(dtype, sizing.l_um, ids_a / sizing.w_um, vgs)
    return vgs


class HeldPump:
    """A sized charge pump with its inputs and output held."""

    def __init__(self, circuit: SynthesizedCircuit, transistors: dict[str, TransistorSizing],
                 resistors: dict[str, float], tech: TechParams, spec: ChargePumpSpec):
        """Read the sized circuit.

        :param circuit: a charge pump circuit.
        :param transistors: every transistor's sizing, by ref.
        :param resistors: every resistor's value in Ω, by ref.
        :param tech: the technology; it must have an I–V table.
        :param spec: the charge pump spec.
        """
        iv = IvTable(tech.iv_table)
        self.spec = spec
        self._network = Network(circuit.devices, transistors, resistors, tech, iv, DRIVEN, {})
        self._ibias_v = diode_vgs(iv, "nmos", transistors[MASTER_REF], spec.ibias)

    def _at_rest(self, up: bool, down: bool, vout: float) -> Step:
        """Settle the pump's nodes with its inputs and output held.

        :param up: whether UP is active (``upb`` low).
        :param down: whether DOWN is active (``dn`` high).
        :param vout: the output voltage in V.
        :returns: the last settling step.
        """
        spec = self.spec
        held = np.array([spec.vdd, spec.vss, spec.vss if up else spec.vdd,
                         spec.vdd if down else spec.vss, vout, self._ibias_v])
        x = np.full(self._network.n_nodes, spec.vdd / 2.0)
        step_s = FIRST_STEP_S
        for _ in range(SETTLE_STEPS):
            step = self._network.step(x, held, held, step_s)
            x, step_s = step.x, step_s * STEP_GROWTH
        return step

    def output_current(self, up: bool, down: bool, vout: float) -> float:
        """The current the pump pushes into its output.

        :param up: whether UP is active.
        :param down: whether DOWN is active.
        :param vout: the output voltage in V.
        :returns: the current in A; negative when the pump pulls it out.
        """
        return -float(self._at_rest(up, down, vout).supplied[DRIVEN.index("out")])

    def supply_current(self, vout: float) -> float:
        """The current the pump draws from its supply with both switches off.

        :param vout: the output voltage in V.
        :returns: the current in A.
        """
        return float(self._at_rest(False, False, vout).supplied[DRIVEN.index("vdd!")])


def current_readings(pump: HeldPump) -> dict:
    """A held pump's currents over its output range, and at rest.

    :param pump: the pump.
    :returns: ``up_a`` and ``down_a``, the up and the down current in A at
        each of :func:`output_levels` (both positive), and ``supply_a``, the
        supply current in A with both switches off and the output mid-range.
    """
    levels = output_levels(pump.spec)
    return {"up_a": np.array([pump.output_current(True, False, v) for v in levels]),
            "down_a": np.array([-pump.output_current(False, True, v) for v in levels]),
            "supply_a": pump.supply_current(pump.spec.vout_mid)}


def at_mid_range(current_a: np.ndarray) -> float:
    """A swept current's value with the output mid-range.

    :param current_a: a current in A over the output range, as swept.
    :returns: its value at the middle of the sweep, in A.
    """
    return float(current_a[len(current_a) // 2])


def current_error(up_a: np.ndarray, down_a: np.ndarray, icp: float) -> float:
    """How far the up or the down current sits from the pump current,
    mid-range.

    :param up_a: the up current in A over the output range, as swept.
    :param down_a: the down current in A over the same range.
    :param icp: the pump current asked for, in A.
    :returns: the larger of the two differences at the middle of the sweep,
        as a fraction of ``icp``.
    """
    return max(abs(at_mid_range(up_a) - icp), abs(at_mid_range(down_a) - icp)) / icp


def current_mismatch(up_a: np.ndarray, down_a: np.ndarray, icp: float) -> float:
    """The largest difference between the up and the down current over the
    output range.

    :param up_a: the up current in A over the output range, as swept.
    :param down_a: the down current in A over the same range.
    :param icp: the pump current asked for, in A.
    :returns: the largest difference, as a fraction of ``icp``.
    """
    return float(np.max(np.abs(up_a - down_a))) / icp
