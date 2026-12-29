"""The charge pump's specification and metrics.

:class:`ChargePumpSpec` is what a charge pump sizing is asked to meet, and
:data:`CHARGE_PUMP_METRICS` the one list of the metrics it reports, in the
:class:`~circuitgenome.sizer.models.MetricDef` form every circuit type shares,
with the criteria a design run ranks its accepted pumps by
(:data:`CHARGE_PUMP_BEST_CRITERIA`).
"""
from __future__ import annotations

from dataclasses import dataclass

from ..models import MetricDef


@dataclass
class ChargePumpSpec:
    """Performance specification for a charge pump sizing.

    The fields up to ``t_pulse`` say what the pump delivers and where it
    runs; the bounds after them are optional, ``None`` meaning unconstrained.

    :param vdd: Supply in V.
    :param ibias: External reference current in A.
    :param icp: The pump current in A: what the pump pushes into its output
        while UP is active, and pulls out of it while DOWN is active.
    :param vout_min: The lowest output voltage the pump must work at, in V.
        In a phase-locked loop, the bottom of the oscillator's control range.
    :param vout_max: The highest output voltage the pump must work at, in V.
    :param t_pulse: The length in s of the UP and DOWN pulses the switching
        metrics are read with.
    :param current_error_max: Maximum current error: how far the up or the
        down current may sit from ``icp`` with the output mid-range, as a
        fraction of ``icp``.
    :param current_mismatch_max: Maximum up/down mismatch: the largest
        difference between the two currents anywhere from ``vout_min`` to
        ``vout_max``, as a fraction of ``icp``.
    :param pulse_charge_error_max: Maximum pulse charge error: how far the
        charge one UP or one DOWN pulse delivers may sit from
        ``icp · t_pulse``, as a fraction of it; the worse of the two.
    :param net_charge_max_c: Maximum net charge in C: what the output is left
        with after UP and DOWN pulse together, either way.
    :param power_max_w: Maximum power in W with both switches off.
    :raises ValueError: when the output range is empty or reaches a rail, or
        a current or the pulse length is not positive.
    """
    vdd: float
    ibias: float
    icp: float
    vout_min: float
    vout_max: float
    t_pulse: float
    current_error_max: float | None = None
    current_mismatch_max: float | None = None
    pulse_charge_error_max: float | None = None
    net_charge_max_c: float | None = None
    power_max_w: float | None = None

    def __post_init__(self):
        """Reject a spec no pump can be sized for: an output range that is
        empty or reaches a rail, or a current or pulse length that is not
        positive."""
        if not self.vss < self.vout_min < self.vout_max < self.vdd:
            raise ValueError(
                f"A charge pump needs 0 < vout_min < vout_max < vdd; got "
                f"{self.vout_min} V, {self.vout_max} V and {self.vdd} V.")
        if min(self.ibias, self.icp, self.t_pulse) <= 0:
            raise ValueError(
                f"A charge pump needs positive ibias, icp and t_pulse; got "
                f"{self.ibias} A, {self.icp} A and {self.t_pulse} s.")

    @property
    def vss(self) -> float:
        """The ground rail, 0 V: a charge pump here runs from one supply.

        :returns: the ground rail's voltage in V, always 0.
        """
        return 0.0

    @property
    def vout_mid(self) -> float:
        """The middle of the output range in V, where the current error, the
        pulse charges and the power are read.

        :returns: the mean of ``vout_min`` and ``vout_max``, in V.
        """
        return 0.5 * (self.vout_min + self.vout_max)


#: The charge pump's metrics, in the order a report lists them; every one is
#: a ceiling.  The power spans decades, so its prediction error is taken on
#: the log scale.
CHARGE_PUMP_METRICS: tuple[MetricDef, ...] = (
    MetricDef("current_error", "Current error", "current_error_max", False, "%", 100.0),
    MetricDef("current_mismatch", "Up/down mismatch", "current_mismatch_max", False,
              "%", 100.0),
    MetricDef("pulse_charge_error", "Pulse charge error", "pulse_charge_error_max", False,
              "%", 100.0),
    MetricDef("net_charge_c", "Net charge, both on", "net_charge_max_c", False, "fC", 1e15),
    MetricDef("power_w", "Power at rest", "power_max_w", False, "µW", 1e6,
              error_scale="log"),
)

#: The best-point criteria a design run ranks accepted charge pumps by: the
#: metric and whether a larger value is better.  ``most_robust`` has no
#: metric: it ranks by the worst normalised margin.
CHARGE_PUMP_BEST_CRITERIA: dict[str, tuple[str | None, bool]] = {
    "lowest_mismatch": ("current_mismatch", False),
    "lowest_pulse_charge_error": ("pulse_charge_error", False),
    "lowest_power": ("power_w", False),
    "most_robust": (None, True),
}
