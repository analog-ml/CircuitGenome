"""The sample-and-hold's specification and metrics.

:class:`SampleHoldSpec` is what a sample-and-hold sizing is asked to meet,
and :data:`SAMPLE_HOLD_METRICS` the one list of the metrics it reports, in
the :class:`~circuitgenome.sizer.models.MetricDef` form every circuit type
shares, with the criteria a design run ranks its accepted circuits by
(:data:`SAMPLE_HOLD_BEST_CRITERIA`).
"""
from __future__ import annotations

from dataclasses import dataclass

from ..models import MetricDef


@dataclass
class SampleHoldSpec:
    """Performance specification for a sample-and-hold sizing.

    The fields up to ``settle_tol`` say where the circuit runs; the bounds
    after them are optional, ``None`` meaning unconstrained.  The hold
    capacitor is not here: the sizer chooses it.

    :param vdd: Supply in V.
    :param ibias: External bias current of the follower in A.
    :param cl: Load capacitance on the output in F.  A one-stage follower
        needs it: without a load its output rings.
    :param vin_min: The lowest input voltage in V.
    :param vin_max: The highest input voltage in V.
    :param t_track: How long the switch stays closed each cycle, in s.
    :param t_hold: How long it stays open, in s.
    :param settle_tol: How close to its final level the output must be to
        count as settled, in V.
    :param acquisition_time_max_s: Maximum acquisition time in s: after the
        switch closes on a full-range step, until the output stays within
        ``settle_tol`` of where it ends.  At most ``t_track``.
    :param pedestal_max_v: Maximum pedestal in V: the jump in the held
        voltage when the switch opens, the largest over the input range.
    :param tracking_error_max_v: Maximum tracking error in V: the steady
        difference between output and input while tracking, the largest over
        the input range.
    :param power_max_w: Maximum power in W.
    :raises ValueError: when the input range is empty or reaches a rail, a
        time, a current, a capacitance or the tolerance is not positive,
        the acquisition bound is longer than ``t_track``, or
        ``pedestal_max_v`` is not positive.
    """
    vdd: float
    ibias: float
    cl: float
    vin_min: float
    vin_max: float
    t_track: float
    t_hold: float
    settle_tol: float
    acquisition_time_max_s: float | None = None
    pedestal_max_v: float | None = None
    tracking_error_max_v: float | None = None
    power_max_w: float | None = None

    def __post_init__(self):
        """Reject a spec no sample-and-hold can be sized for: an input range
        that is empty or reaches a rail, a time, current, capacitance or
        tolerance that is not positive, an acquisition bound longer than
        the track phase, or a pedestal bound that is not positive (the hold
        capacitor is sized as one over it)."""
        if not self.vss < self.vin_min < self.vin_max < self.vdd:
            raise ValueError(
                f"A sample-and-hold needs 0 < vin_min < vin_max < vdd; got "
                f"{self.vin_min} V, {self.vin_max} V and {self.vdd} V.")
        if min(self.ibias, self.cl, self.t_track, self.t_hold, self.settle_tol) <= 0:
            raise ValueError(
                "A sample-and-hold needs positive ibias, cl, t_track, t_hold and "
                "settle_tol.")
        if self.acquisition_time_max_s is not None and \
                self.acquisition_time_max_s > self.t_track:
            raise ValueError(
                f"The acquisition bound, {self.acquisition_time_max_s} s, is longer than "
                f"the track phase, {self.t_track} s.")
        if self.pedestal_max_v is not None and self.pedestal_max_v <= 0:
            raise ValueError(f"pedestal_max_v = {self.pedestal_max_v} V must be positive.")

    @property
    def vss(self) -> float:
        """The ground rail, 0 V: a sample-and-hold here runs from one supply.

        :returns: the ground rail's voltage in V, always 0.
        """
        return 0.0

    @property
    def vin_mid(self) -> float:
        """The middle of the input range in V, where the follower is sized
        to rest.

        :returns: the mean of ``vin_min`` and ``vin_max``, in V.
        """
        return 0.5 * (self.vin_min + self.vin_max)

    @property
    def levels(self) -> tuple[float, float, float]:
        """The input voltages the range is read at, in V: its bottom, its
        middle and its top.

        :returns: ``(vin_min, vin_mid, vin_max)`` in V.
        """
        return self.vin_min, self.vin_mid, self.vin_max


#: The sample-and-hold's metrics, in the order a report lists them; every one
#: is a ceiling.  The acquisition time and the power span decades, so their
#: prediction errors are taken on the log scale.
SAMPLE_HOLD_METRICS: tuple[MetricDef, ...] = (
    MetricDef("acquisition_time_s", "Acquisition time", "acquisition_time_max_s", False,
              "ns", 1e9, error_scale="log"),
    MetricDef("pedestal_v", "Pedestal", "pedestal_max_v", False, "mV", 1e3),
    MetricDef("tracking_error_v", "Tracking error", "tracking_error_max_v", False,
              "mV", 1e3),
    MetricDef("power_w", "Power", "power_max_w", False, "µW", 1e6, error_scale="log"),
)

#: The best-point criteria a design run ranks accepted sample-and-holds by:
#: the metric and whether a larger value is better.  ``most_robust`` has no
#: metric: it ranks by the worst normalised margin.
SAMPLE_HOLD_BEST_CRITERIA: dict[str, tuple[str | None, bool]] = {
    "fastest_acquisition": ("acquisition_time_s", False),
    "lowest_pedestal": ("pedestal_v", False),
    "lowest_power": ("power_w", False),
    "most_robust": (None, True),
}
