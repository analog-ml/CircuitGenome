"""The active filter's specification and metrics.

:class:`FilterSpec` is what a filter sizing is asked to meet, and
:data:`FILTER_METRICS` the one list of the metrics it reports, in the
:class:`~circuitgenome.sizer.models.MetricDef` form every circuit type shares,
with the criteria a design run ranks its accepted filters by
(:data:`FILTER_BEST_CRITERIA`).
"""
from __future__ import annotations

import math
from dataclasses import dataclass

from ..models import MetricDef

#: How far above the cutoff the stopband attenuation is read when the spec
#: names no frequency: one decade, where an ideal second-order filter is
#: 40 dB down.
STOPBAND_DECADES = 1.0


@dataclass
class FilterSpec:
    """Performance specification for a second-order low-pass filter sizing.

    The first seven fields say which filter is wanted and where it runs; the
    bounds after them are optional, ``None`` meaning unconstrained.

    :param vdd: Supply in V.
    :param f_cutoff_hz: The cutoff in Hz: the network's natural frequency
        ``f0``.  With the default ``q`` it is where the response is 3 dB
        down.
    :param ibias: External bias current of the op-amp in A; where the
        sizer's bias current starts.
    :param cl: Load capacitance on the output in F.
    :param q: The corner's quality factor: ``1/√2`` (the default) is the
        Butterworth shape, flat up to the corner; higher makes a bump there.
    :param gain: Size of the passband gain as a ratio.  A multiple-feedback
        filter inverts, so its gain is ``−gain``; a Sallen-Key filter here is
        a follower and reaches only 1.
    :param vcm: The level in V the input rests at, and with it the op-amp's
        inputs and output; ``None`` (the default) puts it at mid-supply.
    :param stopband_freq_hz: Where the stopband attenuation is read, in Hz;
        ``None`` (the default) reads it a decade above the cutoff.
    :param f_cutoff_error_max: Maximum cutoff error: how far the frequency
        where the response is 3 dB below the passband may sit from where this
        filter's ideal response is, as a fraction of it.
    :param gain_error_max_db: Maximum passband gain error in dB: how far the
        low-frequency gain may sit from ``gain``.
    :param peaking_max_db: Maximum peaking in dB: how far the response may
        rise above the ideal response's own highest point (the passband
        level, for ``q`` up to ``1/√2``).
    :param stopband_atten_min_db: Minimum stopband attenuation in dB: how far
        below the passband the response is at ``stopband_freq_hz``.
    :param power_max_w: Maximum power in W: supply current times ``vdd``.
    :raises ValueError: when ``f_cutoff_hz``, ``q`` or ``gain`` is not
        positive, or the stopband frequency is not above the cutoff.
    """
    vdd: float
    f_cutoff_hz: float
    ibias: float
    cl: float
    q: float = 1.0 / math.sqrt(2.0)
    gain: float = 1.0
    vcm: float | None = None
    stopband_freq_hz: float | None = None
    f_cutoff_error_max: float | None = None
    gain_error_max_db: float | None = None
    peaking_max_db: float | None = None
    stopband_atten_min_db: float | None = None
    power_max_w: float | None = None

    def __post_init__(self):
        for name in ("f_cutoff_hz", "q", "gain"):
            if getattr(self, name) <= 0:
                raise ValueError(f"A filter needs {name} > 0; got {getattr(self, name)}.")
        if self.stopband_hz <= self.f_cutoff_hz:
            raise ValueError(
                f"The stopband frequency must be above the cutoff; got "
                f"{self.stopband_hz} Hz against {self.f_cutoff_hz} Hz.")

    @property
    def vss(self) -> float:
        """The ground rail, 0 V: a filter here runs from one supply."""
        return 0.0

    @property
    def vcm_v(self) -> float:
        """The input's rest level in V: ``vcm`` when given, else mid-supply."""
        return self.vcm if self.vcm is not None else self.vdd / 2.0

    @property
    def stopband_hz(self) -> float:
        """Where the stopband attenuation is read, in Hz: ``stopband_freq_hz``
        when given, else :data:`STOPBAND_DECADES` above the cutoff."""
        if self.stopband_freq_hz is not None:
            return self.stopband_freq_hz
        return self.f_cutoff_hz * 10.0 ** STOPBAND_DECADES


#: The filter's metrics, in the order a report lists them.  The three errors
#: and the power are ceilings; the stopband attenuation is a floor.  Power
#: spans decades, so its prediction error is taken on the log scale.
FILTER_METRICS: tuple[MetricDef, ...] = (
    MetricDef("f_cutoff_error", "Cutoff error", "f_cutoff_error_max", False, "%", 1e2),
    MetricDef("gain_error_db", "Passband gain error", "gain_error_max_db", False, "dB"),
    MetricDef("peaking_db", "Peaking", "peaking_max_db", False, "dB"),
    MetricDef("stopband_atten_db", "Stopband attenuation", "stopband_atten_min_db", True,
              "dB"),
    MetricDef("power_w", "Power", "power_max_w", False, "mW", 1e3, error_scale="log"),
)

#: The best-point criteria a design run ranks accepted filters by: the metric
#: and whether a larger value is better.  ``most_robust`` has no metric: it
#: ranks by the worst normalised margin.
FILTER_BEST_CRITERIA: dict[str, tuple[str | None, bool]] = {
    "lowest_power": ("power_w", False),
    "lowest_cutoff_error": ("f_cutoff_error", False),
    "highest_stopband_attenuation": ("stopband_atten_db", True),
    "most_robust": (None, True),
}
