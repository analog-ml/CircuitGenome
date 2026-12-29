"""The comparator's specification and metrics.

:class:`ComparatorSpec` is what a comparator sizing is asked to meet, and
:data:`COMPARATOR_METRICS` the one list of the metrics it reports, in the
:class:`~circuitgenome.sizer.models.MetricDef` form every circuit type shares,
with the criteria a design run ranks its accepted comparators by
(:data:`COMPARATOR_BEST_CRITERIA`).
"""
from __future__ import annotations

from dataclasses import dataclass

from ..models import MetricDef


@dataclass
class ComparatorSpec:
    """Performance specification for a clocked comparator sizing.

    The first six fields are the operating point.  ``delay_max_s`` is the
    bound the sizer sizes to, so it is required; the bounds after it are
    optional, ``None`` meaning unconstrained.

    :param vdd: Supply in V.
    :param vcm: Input common mode in V.
    :param overdrive_v: The differential input ``|inp − inn|`` in V the
        decision delay is measured at.
    :param f_clk: Clock frequency in Hz, at a 50 % duty cycle.
    :param t_rise: The clock's rise and fall time in s.
    :param cl: Load capacitance on each output in F.
    :param delay_max_s: Maximum decision delay in s: from the clock's
        evaluation edge at 50 % until ``|outp − outn|`` reaches ``vdd/2``, at
        ``overdrive_v``.
    :param energy_max_j: Maximum energy drawn from ``vdd`` per decision, in J.
    :param reset_max_s: Maximum reset time in s: from the clock's reset edge at
        50 % until every reset node is within 10 % of the rail it resets to.
    :param offset_max_v: Maximum input-referred offset in V, as one standard
        deviation over device mismatch: the spread, from one manufactured
        comparator to the next, of the input at which the decision flips.
        The sizer widens the input pair and the latch to meet it.
    :param input_cm_min_v: The lowest input common mode the comparator must
        still work at, in V: decide every decision the right way within
        ``delay_max_s``.  A ceiling on the lowest common mode it works at.
    :param input_cm_max_v: The highest input common mode it must still work
        at, in V: a floor on the highest one it works at.
    :param kickback_max_c: Maximum kickback charge in C: the charge either
        input takes from the source driving it over one decision, and gives
        back at the reset.  The sizer predicts it and does not size to it.
    :param noise_max_v: Maximum input-referred noise in V, as one standard
        deviation over the devices' thermal noise: the spread, from one
        decision to the next of the same comparator, of the input at which
        the decision flips.  The sizer predicts it and does not size to it.
    :raises ValueError: when the operating point cannot work: ``vcm`` outside
        the rails, a non-positive overdrive or load, clock edges longer than
        half a period, a delay or reset bound longer than the half-period
        it must fit in, a non-positive offset, kickback or noise bound, or a
        common-mode bound on the wrong side of ``vcm``.
    """
    vdd: float
    vcm: float
    overdrive_v: float
    f_clk: float
    t_rise: float
    cl: float
    delay_max_s: float
    energy_max_j: float | None = None
    reset_max_s: float | None = None
    offset_max_v: float | None = None
    input_cm_min_v: float | None = None
    input_cm_max_v: float | None = None
    kickback_max_c: float | None = None
    noise_max_v: float | None = None

    def __post_init__(self):
        """Reject an operating point that cannot work: ``vcm`` outside the
        rails, a non-positive overdrive or load, clock edges or a time bound
        that do not fit in half a period, a non-positive offset, kickback or
        noise bound, or a common-mode bound on the wrong side of ``vcm``."""
        if not 0.0 < self.vcm < self.vdd:
            raise ValueError(f"A comparator needs 0 < vcm < vdd; got vcm={self.vcm} V, "
                             f"vdd={self.vdd} V.")
        if self.overdrive_v <= 0 or self.cl <= 0:
            raise ValueError(f"A comparator needs a positive overdrive and load; got "
                             f"{self.overdrive_v} V and {self.cl} F.")
        if not 0.0 < self.t_rise < self.half_period:
            raise ValueError(f"The clock's {self.t_rise} s edges do not fit in its "
                             f"{self.half_period} s half-period.")
        for name in ("delay_max_s", "reset_max_s"):
            bound = getattr(self, name)
            if bound is not None and not 0.0 < bound <= self.half_period:
                raise ValueError(f"{name} = {bound} s must be positive and fit in the "
                                 f"clock's {self.half_period} s half-period.")
        if self.offset_max_v is not None and self.offset_max_v <= 0:
            raise ValueError(f"offset_max_v = {self.offset_max_v} V must be positive.")
        if self.kickback_max_c is not None and self.kickback_max_c <= 0:
            raise ValueError(f"kickback_max_c = {self.kickback_max_c} C must be positive.")
        if self.noise_max_v is not None and self.noise_max_v <= 0:
            raise ValueError(f"noise_max_v = {self.noise_max_v} V must be positive.")
        low = self.vcm if self.input_cm_min_v is None else self.input_cm_min_v
        high = self.vcm if self.input_cm_max_v is None else self.input_cm_max_v
        if not low <= self.vcm <= high:
            raise ValueError(f"The input common-mode range {low} V to {high} V must "
                             f"hold vcm = {self.vcm} V.")

    @property
    def vss(self) -> float:
        """The ground rail, 0 V: a comparator here runs from one supply.

        :returns: the ground rail's voltage in V, always 0.
        """
        return 0.0

    @property
    def half_period(self) -> float:
        """Half the clock period in s: the time one decision, or one reset, has.

        :returns: ``0.5 / f_clk`` in s.
        """
        return 0.5 / self.f_clk


#: The comparator's metrics, in the order a report lists them.  The first
#: four, the kickback charge and the noise are ceilings whose errors are taken
#: on the log scale: they span decades.  The two before the kickback charge
#: are the ends of the input common-mode range.
COMPARATOR_METRICS: tuple[MetricDef, ...] = (
    MetricDef("delay_s", "Decision delay", "delay_max_s", False, "ps", 1e12,
              error_scale="log"),
    MetricDef("energy_j", "Energy per decision", "energy_max_j", False, "fJ", 1e15,
              error_scale="log"),
    MetricDef("reset_s", "Reset time", "reset_max_s", False, "ps", 1e12,
              error_scale="log"),
    MetricDef("offset_sigma_v", "Input-referred offset (1σ)", "offset_max_v", False,
              "mV", 1e3, error_scale="log"),
    MetricDef("input_cm_min_v", "Lowest input common mode", "input_cm_min_v", False, "V"),
    MetricDef("input_cm_max_v", "Highest input common mode", "input_cm_max_v", True, "V"),
    MetricDef("kickback_c", "Kickback charge", "kickback_max_c", False, "fC", 1e15,
              error_scale="log"),
    MetricDef("noise_sigma_v", "Input-referred noise (1σ)", "noise_max_v", False,
              "µV", 1e6, error_scale="log"),
)

#: The best-point criteria a design run ranks accepted comparators by: the
#: metric and whether a larger value is better.  ``most_robust`` has no
#: metric: it ranks by the worst normalised margin.
COMPARATOR_BEST_CRITERIA: dict[str, tuple[str | None, bool]] = {
    "lowest_delay": ("delay_s", False),
    "lowest_energy": ("energy_j", False),
    "most_robust": (None, True),
}
