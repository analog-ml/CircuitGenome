"""The op-amp's specification and metrics.

:class:`SizingSpec` is what an op-amp sizing is asked to meet.  The table of
metric definitions (:data:`OPAMP_METRICS`) is here too, next to the spec
whose fields it names, with the best-point criteria that rank designs by
those metrics (:data:`BEST_CRITERIA`), the normalised margin a measurement is
judged by (:func:`normalized_margins`, :func:`worst_margin`) and the analytic
gain gate that keeps a hopeless prediction away from SPICE
(:func:`analytic_gain_gate`).
The data every circuit type shares -- the technology and one transistor's
sizing -- is in :mod:`circuitgenome.sizer.models`.
"""
from __future__ import annotations
import math
from dataclasses import dataclass

from ..network.rails import rail_level


@dataclass
class SizingSpec:
    """Performance specification for initial sizing.

    All performance bounds are optional — ``None`` means unconstrained.

    :param vdd: Positive supply voltage in V.
    :param vss: Negative supply voltage in V (0.0 for single supply).
    :param ibias: External input bias current in A.
    :param cl: Output load capacitance in F.
    :param second_stage_current_ratio: Second-stage quiescent current as a
        multiple of ``ibias``  (``iDS_2 = ratio × ibias``). Default 2.0.
    :param gain_min_db: Minimum open-loop DC gain in dB.
    :param gbw_min_hz: Minimum unity-gain bandwidth in Hz.
    :param phase_margin_min_deg: Minimum phase margin in degrees.
    :param slew_rate_min_vps: Minimum slew rate in V/s.
    :param power_max_w: Maximum total quiescent power in W.
    :param output_swing_max_v: Maximum output voltage in V (absolute, e.g. 4.6 for a 5V supply).
    :param output_swing_min_v: Minimum output voltage in V (absolute, e.g. 0.4).
    :param cmrr_min_db: Minimum CMRR in dB.
    :param psrr_min_db: Minimum PSRR in dB (positive supply, approximate).
    :param vcm_v: Input common mode in V; ``None`` (the default) puts it at
        the supply midpoint.  The unity-feedback benches hold a single-ended
        output at the same level.  Single-ended amplifiers only: a
        fully-differential amplifier's output common mode stays at the
        midpoint, so :func:`~.sizer.size_circuit` refuses any other level
        for one.
    :param vout_level_v: Quiescent level of a single-ended amplifier's output
        in V; ``None`` (the default) puts it at the input common mode, where
        the unity-feedback benches hold it.  An LDO's error amplifier sets it:
        its output sits at the pass device's gate, not at its inputs' level.
    """
    vdd: float
    vss: float
    ibias: float
    cl: float
    second_stage_current_ratio: float = 2.0
    third_stage_current_ratio: float = 5.0
    gain_min_db: float | None = None
    gbw_min_hz: float | None = None
    phase_margin_min_deg: float | None = None
    slew_rate_min_vps: float | None = None
    power_max_w: float | None = None
    output_swing_max_v: float | None = None
    output_swing_min_v: float | None = None
    cmrr_min_db: float | None = None
    psrr_min_db: float | None = None
    vcm_v: float | None = None
    vout_level_v: float | None = None

    @property
    def vcm(self) -> float:
        """Input common mode: ``vcm_v`` when set, else the supply midpoint."""
        return (self.vdd + self.vss) / 2.0 if self.vcm_v is None else self.vcm_v

    @property
    def vout_level(self) -> float:
        """Single-ended output level: ``vout_level_v`` when set, else :attr:`vcm`."""
        return self.vcm if self.vout_level_v is None else self.vout_level_v

    def rail_v(self, net: str) -> float:
        """DC level of supply net ``net`` (:func:`~.rails.rail_level`).

        :param net: a rail net, e.g. ``"vdd!"``.
        :returns: the level in V.
        """
        return rail_level(net, self.vdd, self.vss)


@dataclass(frozen=True)
class MetricDef:
    """One performance metric: its key, the spec field that constrains it and
    how a report shows it.

    :param key: the metric's key in ``SizingResult.metrics``, in the dict
        ``simulate_metrics`` returns and in every margins dict, e.g.
        ``"gbw_hz"``.
    :param label: its name in a report, e.g. ``"GBW"``.
    :param spec_field: the :class:`SizingSpec` field that constrains it, e.g.
        ``"gbw_min_hz"``.
    :param is_min: ``True`` when that field is a floor the metric must reach,
        ``False`` when it is a ceiling the metric must stay under.
    :param display_unit: the unit a report shows it in, e.g. ``"MHz"``.
    :param display_scale: what the stored value, in SI units, is multiplied by
        to get ``display_unit``, e.g. ``1e-6``.
    :param retarget_scale: how the retarget loop
        (:mod:`~circuitgenome.sizer.opamp.retarget`) moves this metric's target by
        a measured shortfall: ``"additive"`` adds it (dB, degrees, volts),
        ``"ratio"`` multiplies by it (Hz, V/s).  ``None`` when the sizer does
        not steer on this target, so moving it cannot fix a miss.
    :param error_scale: the scale this metric's prediction error is taken on:
        ``"additive"`` (measured − predicted) for dB, degrees and volts,
        ``"log"`` (ln measured/predicted) for the figures that span decades
        (GBW, slew rate, power).  The knob search
        (:mod:`~circuitgenome.sizer.opamp.knob_search`) models the error on
        this scale.
    """
    key: str
    label: str
    spec_field: str
    is_min: bool
    display_unit: str
    display_scale: float = 1.0
    retarget_scale: str | None = None
    error_scale: str = "additive"

    def margin(self, value: float, spec: SizingSpec) -> float | None:
        """How far ``value`` clears the spec, in the metric's own unit.

        :param value: the metric, predicted or measured, in SI units.
        :param spec: the spec to hold it against.
        :returns: ``value − limit`` for a floor and ``limit − value`` for a
            ceiling, so a positive margin means the spec is met; ``None``
            when the spec does not constrain this metric.
        """
        limit = getattr(spec, self.spec_field)
        if limit is None:
            return None
        return value - limit if self.is_min else limit - value

    def normalized_margin(self, value: float, spec: SizingSpec) -> float | None:
        """:meth:`margin` as a fraction of the limit, so margins of different
        metrics compare: ``0.02`` clears the spec by 2 %.

        :param value: the metric, predicted or measured, in SI units.
        :param spec: the spec to hold it against.
        :returns: the margin divided by the size of the limit (by 1 when the
            limit is 0); ``None`` when the spec does not constrain this metric.
        """
        raw = self.margin(value, spec)
        return None if raw is None else raw / self._margin_unit(spec)

    def value_at_margin(self, normalized: float, spec: SizingSpec) -> float:
        """The value whose :meth:`normalized_margin` is ``normalized``.

        :param normalized: a normalised margin, e.g. ``0.02``.
        :param spec: the spec; it must constrain this metric.
        :returns: the metric value, in SI units: above the limit for a floor
            and below it for a ceiling when ``normalized`` is positive.
        """
        side = 1.0 if self.is_min else -1.0
        return getattr(spec, self.spec_field) + side * normalized * self._margin_unit(spec)

    def _margin_unit(self, spec: SizingSpec) -> float:
        """What a normalised margin of 1 is worth in the metric's own unit.

        :param spec: the spec; it must constrain this metric.
        :returns: the size of the limit, or 1 when the limit is 0.
        """
        return abs(getattr(spec, self.spec_field)) or 1.0


#: The op-amp's metrics, in the order a report lists them.  The high output
#: edge is a floor (the output must reach at least ``output_swing_max_v``) and
#: the low edge a ceiling.  The sizer never reads ``power_max_w`` or
#: ``psrr_min_db``, so those two have no retarget scale.
OPAMP_METRICS: tuple[MetricDef, ...] = (
    MetricDef("gain_db", "Open-loop gain", "gain_min_db", True, "dB",
              retarget_scale="additive", error_scale="additive"),
    MetricDef("gbw_hz", "GBW", "gbw_min_hz", True, "MHz", 1e-6,
              retarget_scale="ratio", error_scale="log"),
    MetricDef("phase_margin_deg", "Phase margin", "phase_margin_min_deg", True, "°",
              retarget_scale="additive", error_scale="additive"),
    MetricDef("slew_rate_vps", "Slew rate", "slew_rate_min_vps", True, "V/µs", 1e-6,
              retarget_scale="ratio", error_scale="log"),
    MetricDef("power_w", "Quiescent power", "power_max_w", False, "mW", 1e3,
              error_scale="log"),
    MetricDef("cmrr_db", "CMRR", "cmrr_min_db", True, "dB",
              retarget_scale="additive", error_scale="additive"),
    MetricDef("psrr_db", "PSRR+", "psrr_min_db", True, "dB",
              error_scale="additive"),
    MetricDef("output_swing_max_v", "Output swing max", "output_swing_max_v", True, "V",
              retarget_scale="additive", error_scale="additive"),
    MetricDef("output_swing_min_v", "Output swing min", "output_swing_min_v", False, "V",
              retarget_scale="additive", error_scale="additive"),
)

#: :data:`OPAMP_METRICS` by key.
OPAMP_METRIC: dict[str, MetricDef] = {m.key: m for m in OPAMP_METRICS}

#: The best-point criteria, by name: the metric a design is ranked by and
#: whether a larger value is better.  ``most_robust`` has no metric: it ranks
#: by the worst normalised margin (:func:`worst_margin`).  The designer picks
#: its best design points by them, and single-circuit mode
#: (:mod:`~circuitgenome.sizer.opamp.optimize`) takes one as its objective.
BEST_CRITERIA: dict[str, tuple[str | None, bool]] = {
    "highest_gain": ("gain_db", True),
    "highest_gbw": ("gbw_hz", True),
    "highest_phase_margin": ("phase_margin_deg", True),
    "lowest_power": ("power_w", False),
    "most_robust": (None, True),
}


def normalized_margins(measured: dict[str, float | None],
                       spec: SizingSpec) -> dict[str, float]:
    """The normalised margin of every constrained metric that was measured.

    This is the margin the designer accepts a circuit by, and the one the
    retarget loop judges each round by.

    :param measured: metric key -> value, as
        :func:`~circuitgenome.sizer.opamp.verify.simulate.simulate_metrics` returns
        it; ``None`` for a metric that could not be measured.
    :param spec: the spec to hold the metrics against.
    :returns: metric key -> :meth:`MetricDef.normalized_margin`, in report
        order; a metric the spec does not constrain, or that was not measured,
        has no entry (it is unverified, not failed).
    """
    out: dict[str, float] = {}
    for metric in OPAMP_METRICS:
        value = measured.get(metric.key)
        if value is None or getattr(spec, metric.spec_field) is None:
            continue
        out[metric.key] = metric.normalized_margin(value, spec)
    return out



def worst_margin(measured: dict[str, float | None], spec: SizingSpec) -> float:
    """The worst normalised margin of a measurement: the one number a circuit
    is accepted by.

    It is at least 0 exactly when the designer accepts the circuit: every
    metric the spec constrains was measured and clears its limit.  The
    retarget loop and the knob search rank and judge their rounds by it.

    :param measured: metric key -> value, as
        :func:`~circuitgenome.sizer.opamp.verify.simulate.simulate_metrics` returns
        it; ``None`` for a metric that could not be measured.
    :param spec: the spec to hold the metrics against.
    :returns: the smallest of :func:`normalized_margins`; ``-inf`` when a
        constrained metric was not measured, since the designer cannot accept
        the circuit then, and ``inf`` when the spec constrains nothing.
    """
    margins = normalized_margins(measured, spec)
    constrained = sum(getattr(spec, m.spec_field) is not None for m in OPAMP_METRICS)
    if len(margins) < constrained:
        return -math.inf
    return min(margins.values(), default=math.inf)


#: How far the sizer's own gain prediction may fall below ``gain_min_db``, in
#: dB, before the circuit is rejected without a SPICE bench (issue #125).  The
#: prediction matches ngspice to within 0.1 dB on the circuits this catches
#: (e.g. resistor-load first stages whose gm2 is held at its ceiling), so they
#: cannot recover in SPICE; a circuit within the band still goes to SPICE,
#: which stays the only authority for accepting it.
ANALYTIC_GAIN_TOL_DB = 3.0


def analytic_gain_gate(predicted: dict[str, float | None], spec: SizingSpec) -> str:
    """The analytic gain gate: whether a sizing's own gain prediction rules
    out SPICE.

    The designer applies it before the bench, and the knob search screens
    its candidates with it.

    :param predicted: the sizing's predicted metrics
        (:attr:`SizingResult.metrics <circuitgenome.sizer.models.SizingResult>`).
    :param spec: the spec.
    :returns: why the circuit is rejected when the predicted gain falls more
        than :data:`ANALYTIC_GAIN_TOL_DB` below ``gain_min_db``; ``""`` when
        it may go to SPICE (also when the spec sets no gain floor or no gain
        was predicted).
    """
    gain = predicted.get("gain_db")
    if (spec.gain_min_db is not None and gain is not None
            and gain < spec.gain_min_db - ANALYTIC_GAIN_TOL_DB):
        return (f"analytic gain_db {gain:.1f} < spec {spec.gain_min_db:.1f} - "
                f"{ANALYTIC_GAIN_TOL_DB:.0f} tolerance — SPICE skipped")
    return ""
