"""The bandgap reference's specification and metrics.

:class:`BandgapSpec` is what a bandgap sizing is asked to meet, and
:data:`BANDGAP_METRICS` the one list of the metrics it reports, in the
:class:`~circuitgenome.sizer.models.MetricDef` form every circuit type shares,
with the criteria a design run ranks its accepted bandgaps by
(:data:`BANDGAP_BEST_CRITERIA`).
"""
from __future__ import annotations

from dataclasses import dataclass

from ..models import MetricDef
from ..spice.temperature import temperature_grid
from .core import TEMP_STEP_C

#: How far below and above ``vdd`` the supply range reaches when the spec
#: names no ``vdd_min`` or ``vdd_max``, as a fraction of ``vdd``.
SUPPLY_SPAN = 0.1


@dataclass
class BandgapSpec:
    """Performance specification for a bandgap reference sizing.

    The fields up to ``temp_max_c`` say where the reference runs; the bounds
    after them are optional, ``None`` meaning unconstrained.

    The output is not freely settable in this circuit.  The sizer makes it as
    flat over temperature as the PNP allows, and it then lands near 1.2 V;
    ``vref`` is the level it is held against, like an LDO's ``vout``.

    :param vdd: Supply in V.
    :param ibias: External bias current of the op-amp in A.  Each of the
        core's three branches is set to carry the same current at 27 °C.
    :param cl: Load capacitance on the output in F.
    :param vref: The output's target in V.
    :param pnp_ratio: How many unit PNPs the group has, against the single
        one beside it.
    :param vdd_min: The lowest supply in V; ``None`` (the default) is
        :data:`SUPPLY_SPAN` below ``vdd``.
    :param vdd_max: The highest supply in V; ``None`` (the default) is
        :data:`SUPPLY_SPAN` above ``vdd``.
    :param temp_min_c: The lowest temperature in °C.
    :param temp_max_c: The highest temperature in °C, at least one step of
        the drift's sweep (:data:`~.core.TEMP_STEP_C`) above ``temp_min_c``:
        a drift is read between at least two temperatures.
    :param vref_error_max_v: Maximum output error in V: how far the output
        may sit from ``vref`` at 27 °C and ``vdd``.
    :param temp_drift_max_ppm_per_c: Maximum temperature drift in ppm/°C:
        the output's total movement between ``temp_min_c`` and
        ``temp_max_c``, over its mean and over the range.
    :param line_reg_max_v_per_v: Maximum line regulation: the change of the
        output per volt of supply, between ``vdd_min`` and ``vdd_max``.
    :param psrr_min_db: Minimum power-supply rejection at low frequency in dB.
    :param supply_current_max_a: Maximum supply current in A, at 27 °C.
    :param phase_margin_min_deg: Minimum phase margin of the loop in degrees.
    :raises ValueError: when the PNP group is not larger than one device, the
        temperature range is shorter than one step of the drift's sweep, the
        supply range is empty, ``vdd`` lies outside the supply range, or
        ``vref_error_max_v`` or ``line_reg_max_v_per_v`` is not positive.
    """
    vdd: float
    ibias: float
    cl: float
    vref: float = 1.2
    pnp_ratio: int = 8
    vdd_min: float | None = None
    vdd_max: float | None = None
    temp_min_c: float = -40.0
    temp_max_c: float = 125.0
    vref_error_max_v: float | None = None
    temp_drift_max_ppm_per_c: float | None = None
    line_reg_max_v_per_v: float | None = None
    psrr_min_db: float | None = None
    supply_current_max_a: float | None = None
    phase_margin_min_deg: float | None = None

    def __post_init__(self):
        """Reject a spec no bandgap can be sized for: a PNP group of one, a
        temperature range too short to read a drift over, a supply range
        that is empty or leaves ``vdd`` out, or an output-error or
        line-regulation bound that is not positive (the op-amp's gain is
        sized as one over each)."""
        if self.pnp_ratio < 2:
            raise ValueError(
                f"A bandgap needs a PNP group of at least 2; got pnp_ratio={self.pnp_ratio}.")
        if len(temperature_grid(self.temp_min_c, self.temp_max_c, TEMP_STEP_C)) < 2:
            raise ValueError(
                f"A bandgap's drift is read every {TEMP_STEP_C:g} °C, so temp_max_c must "
                f"be at least that far above temp_min_c; got {self.temp_min_c} °C and "
                f"{self.temp_max_c} °C.")
        if not self.supply_low <= self.vdd <= self.supply_high or \
                self.supply_low == self.supply_high:
            raise ValueError(
                f"A bandgap needs vdd_min <= vdd <= vdd_max over a range; got "
                f"{self.supply_low} V, {self.vdd} V and {self.supply_high} V.")
        for name, unit in (("vref_error_max_v", "V"), ("line_reg_max_v_per_v", "V/V")):
            bound = getattr(self, name)
            if bound is not None and bound <= 0:
                raise ValueError(f"{name} = {bound} {unit} must be positive.")

    @property
    def vss(self) -> float:
        """The ground rail, 0 V: a bandgap here runs from one supply.

        :returns: the ground rail's voltage in V, always 0.
        """
        return 0.0

    @property
    def supply_low(self) -> float:
        """The lowest supply in V: ``vdd_min`` when given, else
        :data:`SUPPLY_SPAN` below ``vdd``.

        :returns: the lowest supply in V.
        """
        return self.vdd_min if self.vdd_min is not None else self.vdd * (1.0 - SUPPLY_SPAN)

    @property
    def supply_high(self) -> float:
        """The highest supply in V: ``vdd_max`` when given, else
        :data:`SUPPLY_SPAN` above ``vdd``.

        :returns: the highest supply in V.
        """
        return self.vdd_max if self.vdd_max is not None else self.vdd * (1.0 + SUPPLY_SPAN)


#: The bandgap's metrics, in the order a report lists them.  The output
#: error, the drift, the line regulation and the supply current are ceilings;
#: the PSRR and the phase margin are floors.  Drift, line regulation and
#: supply current span decades, so their prediction errors are taken on the
#: log scale.
BANDGAP_METRICS: tuple[MetricDef, ...] = (
    MetricDef("vref_error_v", "Output error", "vref_error_max_v", False, "mV", 1e3),
    MetricDef("temp_drift_ppm_per_c", "Temperature drift", "temp_drift_max_ppm_per_c",
              False, "ppm/°C", error_scale="log"),
    MetricDef("line_reg_v_per_v", "Line regulation", "line_reg_max_v_per_v", False,
              "mV/V", 1e3, error_scale="log"),
    MetricDef("psrr_db", "PSRR", "psrr_min_db", True, "dB"),
    MetricDef("supply_current_a", "Supply current", "supply_current_max_a", False,
              "µA", 1e6, error_scale="log"),
    MetricDef("phase_margin_deg", "Phase margin", "phase_margin_min_deg", True, "°"),
)

#: The best-point criteria a design run ranks accepted bandgaps by: the
#: metric and whether a larger value is better.  ``most_robust`` has no
#: metric: it ranks by the worst normalised margin.
BANDGAP_BEST_CRITERIA: dict[str, tuple[str | None, bool]] = {
    "lowest_drift": ("temp_drift_ppm_per_c", False),
    "lowest_supply_current": ("supply_current_a", False),
    "best_line_regulation": ("line_reg_v_per_v", False),
    "most_robust": (None, True),
}
