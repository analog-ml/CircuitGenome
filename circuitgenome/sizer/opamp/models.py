"""The op-amp's specification and metrics.

:class:`SizingSpec` is what an op-amp sizing is asked to meet.  The table of
metric definitions (:data:`OPAMP_METRICS`) is here too, next to the spec
whose fields it names, with the best-point criteria that rank designs by
those metrics (:data:`BEST_CRITERIA`), the normalised margin a measurement is
judged by over that table (:func:`normalized_margins`, :func:`worst_margin`)
and the analytic gain gate that keeps a hopeless prediction away from SPICE
(:func:`analytic_gain_gate`).
The data every circuit type shares -- the technology, one transistor's
sizing, the form of a metric definition and the margin rules -- is in
:mod:`circuitgenome.sizer.models`.
"""
from __future__ import annotations
from dataclasses import dataclass

from ..models import MetricDef
from ..models import normalized_margins as _normalized_margins
from ..models import worst_margin as _worst_margin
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
    :param third_stage_current_ratio: Third-stage quiescent current as a
        multiple of ``ibias``  (``iDS_3 = ratio × ibias``). Default 5.0.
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
        """Input common mode: ``vcm_v`` when set, else the supply midpoint.

        :returns: the level in V.
        """
        return (self.vdd + self.vss) / 2.0 if self.vcm_v is None else self.vcm_v

    @property
    def vout_level(self) -> float:
        """Single-ended output level: ``vout_level_v`` when set, else :attr:`vcm`.

        :returns: the level in V.
        """
        return self.vcm if self.vout_level_v is None else self.vout_level_v

    def rail_v(self, net: str) -> float:
        """DC level of supply net ``net`` (:func:`~.rails.rail_level`).

        :param net: a rail net, e.g. ``"vdd!"``.
        :returns: the level in V.
        """
        return rail_level(net, self.vdd, self.vss)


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
    """The normalised margin of every constrained op-amp metric that was
    measured: :func:`~circuitgenome.sizer.models.normalized_margins` over
    :data:`OPAMP_METRICS`.

    This is the margin the designer accepts a circuit by, and the one the
    retarget loop judges each round by.

    :param measured: metric key -> value, as
        :func:`~circuitgenome.sizer.opamp.verify.simulate.simulate_metrics` returns
        it; ``None`` for a metric that could not be measured.
    :param spec: the spec to hold the metrics against.
    :returns: metric key -> normalised margin, in report order.
    """
    return _normalized_margins(measured, spec, OPAMP_METRICS)


def worst_margin(measured: dict[str, float | None], spec: SizingSpec) -> float:
    """The worst normalised margin of an op-amp measurement:
    :func:`~circuitgenome.sizer.models.worst_margin` over :data:`OPAMP_METRICS`.

    The retarget loop and the knob search rank and judge their rounds by it.

    :param measured: metric key -> value, as
        :func:`~circuitgenome.sizer.opamp.verify.simulate.simulate_metrics` returns
        it; ``None`` for a metric that could not be measured.
    :param spec: the spec to hold the metrics against.
    :returns: the smallest normalised margin; ``-inf`` when a constrained
        metric was not measured, ``inf`` when the spec constrains nothing.
    """
    return _worst_margin(measured, spec, OPAMP_METRICS)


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
