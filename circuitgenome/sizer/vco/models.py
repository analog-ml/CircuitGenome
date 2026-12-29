"""The VCO's specification and metrics.

:class:`VcoSpec` is what a VCO sizing is asked to meet, and
:data:`VCO_METRICS` the one list of the metrics it reports, in the
:class:`~circuitgenome.sizer.models.MetricDef` form every circuit type shares,
with the criteria a design run ranks its accepted VCOs by
(:data:`VCO_BEST_CRITERIA`).
"""
from __future__ import annotations

from dataclasses import dataclass

from ..models import MetricDef


@dataclass
class VcoSpec:
    """Performance specification for a VCO sizing.

    The tuning range is asked for as two bounds: the frequency at
    ``vctrl_min`` must stay under ``f_low_max_hz`` and the frequency at
    ``vctrl_max`` must reach ``f_high_min_hz``, so the VCO covers every
    frequency between them.  ``f_high_min_hz`` is the bound the sizer sizes
    to, so it is required.

    :param vdd: Supply in V.
    :param vctrl_min: The lowest control voltage in V.
    :param vctrl_max: The highest control voltage in V.
    :param cl: Load capacitance on the output in F.
    :param f_high_min_hz: Minimum frequency at ``vctrl_max`` in Hz.
    :param f_low_max_hz: Maximum frequency at ``vctrl_min`` in Hz.
    :param power_max_w: Maximum power drawn from ``vdd`` at ``vctrl_max``, in W.
    :param kvco_max_hz_per_v: Maximum tuning gain ``K_VCO`` in Hz/V: the
        steepest slope of the frequency against ``vctrl`` over the range.
    :param kvco_linearity_min: Minimum tuning linearity: the shallowest slope
        of the tuning curve over the steepest, between 0 and 1.
    :param supply_pushing_max_hz_per_v: Maximum supply sensitivity in Hz/V:
        how far the frequency at ``vctrl_max`` moves per volt of ``vdd``.
    :param period_jitter_max_s: Maximum period jitter at ``vctrl_max`` in s,
        as one standard deviation: how far one period's length wanders from
        the next, from the devices' thermal noise.
    :param phase_noise_max_dbc_hz: Maximum phase noise at ``vctrl_max`` in
        dBc/Hz, ``phase_noise_offset_hz`` away from the carrier.  A negative
        number; a lower one is a cleaner oscillator.
    :param phase_noise_offset_hz: The offset from the carrier, in Hz, the
        phase noise is quoted at.
    :raises ValueError: when the operating point cannot work: the control
        range empty or outside the rails, a non-positive load, a frequency
        range that is empty, a linearity bound outside 0 to 1, or a
        non-positive jitter bound or phase-noise offset.
    """
    vdd: float
    vctrl_min: float
    vctrl_max: float
    cl: float
    f_high_min_hz: float
    f_low_max_hz: float | None = None
    power_max_w: float | None = None
    kvco_max_hz_per_v: float | None = None
    kvco_linearity_min: float | None = None
    supply_pushing_max_hz_per_v: float | None = None
    period_jitter_max_s: float | None = None
    phase_noise_max_dbc_hz: float | None = None
    phase_noise_offset_hz: float = 1.0e6

    def __post_init__(self):
        """Reject an operating point that cannot work: a control range that
        is empty or outside the rails, a non-positive load or frequency, an
        empty frequency range, a linearity bound outside 0 to 1, or a
        non-positive jitter bound or phase-noise offset."""
        if not 0.0 < self.vctrl_min < self.vctrl_max <= self.vdd:
            raise ValueError(f"A VCO needs 0 < vctrl_min < vctrl_max <= vdd; got "
                             f"{self.vctrl_min} V, {self.vctrl_max} V, vdd={self.vdd} V.")
        if self.cl <= 0 or self.f_high_min_hz <= 0:
            raise ValueError(f"A VCO needs a positive load and frequency; got "
                             f"{self.cl} F and {self.f_high_min_hz} Hz.")
        if self.f_low_max_hz is not None and not 0.0 < self.f_low_max_hz < self.f_high_min_hz:
            raise ValueError(f"f_low_max_hz = {self.f_low_max_hz} Hz must be positive and "
                             f"below f_high_min_hz = {self.f_high_min_hz} Hz.")
        if self.kvco_linearity_min is not None and not 0.0 < self.kvco_linearity_min <= 1.0:
            raise ValueError(f"kvco_linearity_min = {self.kvco_linearity_min} must be above "
                             f"0 and at most 1.")
        if self.period_jitter_max_s is not None and self.period_jitter_max_s <= 0:
            raise ValueError(f"period_jitter_max_s = {self.period_jitter_max_s} s must be "
                             f"positive.")
        if self.phase_noise_offset_hz <= 0:
            raise ValueError(f"phase_noise_offset_hz = {self.phase_noise_offset_hz} Hz must "
                             f"be positive.")

    @property
    def vss(self) -> float:
        """The ground rail, 0 V: a VCO here runs from one supply.

        :returns: the ground rail's voltage in V, always 0.
        """
        return 0.0


#: The VCO's metrics, in the order a report lists them.  Their errors are
#: taken on the log scale, since frequency, power and jitter span decades; the
#: linearity is a ratio and the phase noise is in dB, so their errors are
#: differences.
VCO_METRICS: tuple[MetricDef, ...] = (
    MetricDef("f_low_hz", "Frequency at vctrl_min", "f_low_max_hz", False, "MHz", 1e-6,
              error_scale="log"),
    MetricDef("f_high_hz", "Frequency at vctrl_max", "f_high_min_hz", True, "MHz", 1e-6,
              error_scale="log"),
    MetricDef("power_w", "Power at vctrl_max", "power_max_w", False, "mW", 1e3,
              error_scale="log"),
    MetricDef("kvco_hz_per_v", "Tuning gain K_VCO", "kvco_max_hz_per_v", False, "MHz/V",
              1e-6, error_scale="log"),
    MetricDef("kvco_linearity", "Tuning linearity", "kvco_linearity_min", True, ""),
    MetricDef("supply_pushing_hz_per_v", "Supply sensitivity", "supply_pushing_max_hz_per_v",
              False, "MHz/V", 1e-6, error_scale="log"),
    MetricDef("period_jitter_s", "Period jitter (1σ)", "period_jitter_max_s", False,
              "fs", 1e15, error_scale="log"),
    MetricDef("phase_noise_dbc_hz", "Phase noise", "phase_noise_max_dbc_hz", False,
              "dBc/Hz"),
)

#: The best-point criteria a design run ranks accepted VCOs by: the metric and
#: whether a larger value is better.  ``most_robust`` has no metric: it ranks
#: by the worst normalised margin.
VCO_BEST_CRITERIA: dict[str, tuple[str | None, bool]] = {
    "lowest_power": ("power_w", False),
    "highest_frequency": ("f_high_hz", True),
    "most_robust": (None, True),
}
