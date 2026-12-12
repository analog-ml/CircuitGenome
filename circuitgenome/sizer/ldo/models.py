"""The LDO's specification and metrics.

:class:`LdoSpec` is what an LDO sizing is asked to meet, and
:data:`LDO_METRICS` the one list of the metrics it reports, in the
:class:`~circuitgenome.sizer.models.MetricDef` form every circuit type shares,
with the criteria a design run ranks its accepted LDOs by
(:data:`LDO_BEST_CRITERIA`).
"""
from __future__ import annotations

from dataclasses import dataclass

from ..models import MetricDef


@dataclass
class LdoSpec:
    """Performance specification for an LDO sizing.

    The first eight fields are the operating point; the bounds after them are
    optional, ``None`` meaning unconstrained.  One rail, ``vdd``, is the input
    supply (``vin``) for both the error amplifier and the pass device.

    :param vdd: Input supply in V.
    :param vref: Reference voltage in V, the error amplifier's input level.
    :param vout: Regulated output in V; above ``vref`` (the divider divides
        down) and below ``vdd``.
    :param iload_min: Lightest load current in A, drawn by an ideal sink.
    :param iload_max: Heaviest load current in A.
    :param cl: Output capacitance in F.
    :param esr: The output capacitor's series resistance in Ω.
    :param ibias: External bias current of the error amplifier in A.
    :param i_bleed: Current through the feedback divider in A; it also loads
        the output when the external load is light.
    :param dropout_max_v: Maximum dropout in V: how far ``vdd`` may fall to
        ``vout`` with the output still regulated at ``iload_max``.
    :param phase_margin_min_deg: Minimum phase margin in degrees, at the worse
        of ``iload_min`` and ``iload_max``.
    :param loop_gain_min_db: Minimum DC loop gain in dB, at the worse load.
    :param line_reg_max_v_per_v: Maximum line regulation: the change of
        ``vout`` per volt of ``vdd``, at ``iload_max``.
    :param load_reg_max_v_per_a: Maximum load regulation: the change of
        ``vout`` per ampere of load current, at ``iload_max``.
    :param iq_max_a: Maximum quiescent current in A: what the LDO draws from
        ``vdd`` besides its load.
    :param psrr_min_db: Minimum power-supply rejection at low frequency in dB.
    :param droop_max_v: Maximum load-transient droop in V: how far ``vout``
        dips below its level at ``iload_min`` when the load steps to
        ``iload_max``.
    :raises ValueError: when the operating point cannot be regulated: ``vout``
        not between ``vref`` and ``vdd``, or the load range empty or negative.
    """
    vdd: float
    vref: float
    vout: float
    iload_min: float
    iload_max: float
    cl: float
    esr: float
    ibias: float
    i_bleed: float = 5e-6
    dropout_max_v: float | None = None
    phase_margin_min_deg: float | None = None
    loop_gain_min_db: float | None = None
    line_reg_max_v_per_v: float | None = None
    load_reg_max_v_per_a: float | None = None
    iq_max_a: float | None = None
    psrr_min_db: float | None = None
    droop_max_v: float | None = None

    def __post_init__(self):
        if not self.vref < self.vout < self.vdd:
            raise ValueError(
                f"An LDO needs vref < vout < vdd; got vref={self.vref} V, "
                f"vout={self.vout} V, vdd={self.vdd} V.")
        if not 0.0 <= self.iload_min < self.iload_max:
            raise ValueError(
                f"An LDO needs 0 <= iload_min < iload_max; got "
                f"{self.iload_min} A and {self.iload_max} A.")

    @property
    def vss(self) -> float:
        """The ground rail, 0 V: an LDO here runs from one supply."""
        return 0.0

    @property
    def feedback_ratio(self) -> float:
        """The divider's ratio ``vref / vout``, the fraction of the output
        the error amplifier sees."""
        return self.vref / self.vout


#: The LDO's metrics, in the order a report lists them.  Dropout, regulation,
#: quiescent current and droop are ceilings; loop gain, phase margin and PSRR
#: are floors.  The sizer steers on the dropout, the loop gain, the phase
#: margin and the quiescent current, so those four have a retarget scale.
LDO_METRICS: tuple[MetricDef, ...] = (
    MetricDef("dropout_v", "Dropout", "dropout_max_v", False, "mV", 1e3,
              retarget_scale="additive"),
    MetricDef("loop_gain_db", "DC loop gain", "loop_gain_min_db", True, "dB",
              retarget_scale="additive"),
    MetricDef("phase_margin_deg", "Phase margin", "phase_margin_min_deg", True, "°",
              retarget_scale="additive"),
    MetricDef("line_reg_v_per_v", "Line regulation", "line_reg_max_v_per_v", False,
              "mV/V", 1e3, error_scale="log"),
    MetricDef("load_reg_v_per_a", "Load regulation", "load_reg_max_v_per_a", False,
              "mV/mA", error_scale="log"),
    MetricDef("iq_a", "Quiescent current", "iq_max_a", False, "µA", 1e6,
              retarget_scale="ratio", error_scale="log"),
    MetricDef("psrr_db", "PSRR", "psrr_min_db", True, "dB"),
    MetricDef("droop_v", "Load-transient droop", "droop_max_v", False, "mV", 1e3,
              error_scale="log"),
)

#: The best-point criteria a design run ranks accepted LDOs by: the metric and
#: whether a larger value is better.  ``most_robust`` has no metric: it ranks
#: by the worst normalised margin.
LDO_BEST_CRITERIA: dict[str, tuple[str | None, bool]] = {
    "lowest_iq": ("iq_a", False),
    "lowest_dropout": ("dropout_v", False),
    "highest_loop_gain": ("loop_gain_db", True),
    "highest_phase_margin": ("phase_margin_deg", True),
    "most_robust": (None, True),
}
