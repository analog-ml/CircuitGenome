"""
Data models for the Initial Sizing module (Layer 3).

All structures are plain dataclasses that can be freely inspected or passed
between pipeline stages.  The table of metric definitions
(:data:`OPAMP_METRICS`) is here too, next to the spec whose fields it names,
with the normalised margin a measurement is judged by
(:func:`normalized_margins`).
"""
from __future__ import annotations
from dataclasses import dataclass, field


class UnsupportedTechError(ValueError):
    """Raised when a technology cannot be sized by the requested method.

    Currently raised when a PTM/SPICE-model node has no gm/Id LUT: such nodes
    must use the gm/Id pipeline, and the analytical (square-law) sizer is not a
    valid fallback for them.
    """


@dataclass
class MosfetParams:
    """CMOS process parameters for one device polarity.

    :param vth: Threshold voltage in V (positive for NMOS, negative for PMOS).
        Required for square-law techs. ``None`` for gm/Id (LUT) techs:
        the LUT supplies every operating-point voltage, including the load-resistor
        bias seed, so a gm/Id tech needs no hand-curated ``vth`` (issue #158).
    :param mu_cox: Process transconductance parameter µ·Cox in A/V². Required for
        square-law techs; ``None`` for gm/Id (LUT) techs, where sizing
        runs off the LUT and the square-law fit is dead weight (issue #158).
    :param lam: Channel-length modulation coefficient λ in 1/V (always positive).
        Required/optional under the same rule as ``mu_cox``.
    :param gamma: Body-effect coefficient γ in √V (``ΔVth = γ(√(2φF+Vsb) −
        √(2φF))``). Defaults to ``0.0`` — no body-effect correction, which is
        correct for the synthetic square-law SPICE model (``gamma=0``) and any
        tech whose YAML omits it.
    :param phi: Surface-potential term 2φF in V (only meaningful with a
        non-zero ``gamma``). Defaults to ``0.7``.
    :param cox: Gate-oxide capacitance per unit area Cox in F/µm²
        (``εox/tox``). Feeds the gate capacitance ``Cgs = (2/3)·W·L·Cox``
        that places a single-stage OTA's mirror pole (issue #221) and loads
        the RNMC model's nodes. ``None`` when the tech YAML omits it, in which
        case the single-stage phase margin is withheld rather than guessed.
        Unlike ``mu_cox``, this is required by *neither* sizing path: both the
        square-law and gm/Id backends read it only for those capacitances.
    :param cdb: Drain-bulk junction capacitance per µm of gate width in F/µm,
        at a mid-supply drain voltage. Only the RNMC phase-margin model reads
        it, for the third stage's output behind an output buffer (issue #266).
        ``None`` when the tech YAML omits it: drain capacitance is then not
        modelled.
    """
    vth: float | None = None
    mu_cox: float | None = None
    lam: float | None = None
    gamma: float = 0.0
    phi: float = 0.7
    cox: float | None = None
    cdb: float | None = None


@dataclass
class GridSpec:
    """Discrete geometry or capacitance grid.

    :param min: Minimum value (µm for W/L, pF for cap).
    :param max: Maximum value -- for the width grid, the widest *single*
        device the PDK models (a wider total is built from parallel fingers).
    :param step: Discretisation step.
    """
    min: float
    max: float
    step: float

    def snap(self, x: float) -> float:
        """Snap ``x`` to ``step``, clamped to ``[min, max]``."""
        v = round(x / self.step) * self.step
        return float(min(max(v, self.min), self.max))

    def snap_total(self, x: float) -> float:
        """Snap a *total* width ``x`` to ``step``, floored at ``min`` but not
        capped: the netlist splits one past ``max`` into parallel fingers of
        at most ``max`` each (:attr:`TransistorSizing.fingers`)."""
        v = round(x / self.step) * self.step
        return float(max(v, self.min))


@dataclass
class SpiceLib:
    """A foundry PDK referenced via ``.lib`` corner sections (e.g. GF180MCU).

    Unlike ``spice_model`` (a flat ``.include`` of ``.model nmos``/``pmos`` cards,
    as with PTM), a PDK selects a process corner with ``.lib "<file>" <corner>``
    and its devices are **subcircuits** (instantiated with ``X``), so a
    :class:`TechParams` carrying a ``SpiceLib`` also carries a ``device_map``.

    :param file: Resolved path to the corner library (``sm141064.ngspice``).
    :param corner: Default/nominal corner used for sizing characterisation.
    :param design: Optional resolved path to a global settings file to ``.include``
        before the corner ``.lib`` (``design.ngspice``).
    :param corners: Corners to re-measure for the CLI verification table.
    :param mismatch_switch: Name of the library ``.param`` that turns on its
        per-device mismatch models (GF180 ``sw_stat_mismatch``, sky130
        ``mc_mm_switch``); ``None`` when the PDK ships none.  The
        fully-differential CMRR/PSRR benches need it: a matched FD circuit
        rejects common mode and supply exactly.
    """
    file: str
    corner: str = "typical"
    design: str | None = None
    corners: list[str] = field(default_factory=list)
    mismatch_switch: str | None = None


@dataclass
class TechParams:
    """Process technology parameters loaded from a YAML config file.

    :param name: Technology identifier (e.g. ``"generic_parameterized"``).
    :param nmos: NMOS Shichman-Hodges parameters.
    :param pmos: PMOS Shichman-Hodges parameters.
    :param width: Transistor width grid in µm.
    :param length: Transistor length grid in µm.
    :param cap: Compensation capacitor grid in pF.
    :param spice_model: Optional path (relative to the config dir, or absolute)
        to a SPICE ``.model`` card whose ``nmos``/``pmos`` models match the
        netlist (e.g. a BSIM4 ``.pm`` file). When ``None``, the SPICE-verification
        path synthesises a square-law model from ``mu_cox``/``vth``/``lam``.
    :param gmid_lut: Optional path (relative to the config dir, or absolute) to a
        committed gm/Id lookup table (``*_gmid.npz`` from
        ``scripts/extract_tech.py --gm-id``). When present, sizing uses the
        procedural gm/Id path instead of the square-law analytical sizer.
    :param spice_lib: Optional :class:`SpiceLib` for a corner-based foundry PDK.
        Mutually exclusive with ``spice_model``.
    :param device_map: Optional mapping from the generic device type
        (``"nmos"``/``"pmos"``) to the PDK subcircuit name (e.g. ``"nmos_3p3"``).
        Present iff the SPICE deck must instantiate subcircuits (``X``) instead of
        ``.model`` MOSFETs (``M``).
    :param device_handle: Optional mapping from the generic device type to the
        subcircuit-internal BSIM4 instance name used for operating-point reads
        (``@m.xdut.<xref>.<handle>``). ``None`` means the GF180 convention:
        ``m0`` for both polarities. sky130 names the instance after the cell
        (``msky130_fd_pr__nfet_01v8``), so it differs per polarity.
    :param wl_units: Unit convention for the PDK subcircuit ``w=``/``l=``
        instance parameters: ``"m"`` (SI values, GF180) or ``"um"`` (bare
        micron numbers — sky130, whose library sets ``.option scale=1.0u``).
    """
    name: str
    nmos: MosfetParams
    pmos: MosfetParams
    width: GridSpec
    length: GridSpec
    cap: GridSpec
    spice_model: str | None = None
    gmid_lut: str | None = None
    spice_lib: SpiceLib | None = None
    device_map: dict[str, str] | None = None
    device_handle: dict[str, str] | None = None
    wl_units: str = "m"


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

    @property
    def vcm(self) -> float:
        """Input common mode — currently assumed to be the supply midpoint."""
        return (self.vdd + self.vss) / 2.0

    def rail_v(self, net: str) -> float:
        """DC level of supply net ``net``.

        Any net other than ``vdd!`` maps to ``vss``. Correct while every spec is
        single-supply (``vss = 0.0``, so ``gnd! = 0 V``); a dual-supply spec would
        need ``gnd!``/``"0"`` handled separately.
        """
        return self.vdd if net == "vdd!" else self.vss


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
        (:mod:`~circuitgenome.sizer.closed_loop`) moves this metric's target by
        a measured shortfall: ``"additive"`` adds it (dB, degrees, volts),
        ``"ratio"`` multiplies by it (Hz, V/s).  ``None`` when the sizer does
        not steer on this target, so moving it cannot fix a miss.
    """
    key: str
    label: str
    spec_field: str
    is_min: bool
    display_unit: str
    display_scale: float = 1.0
    retarget_scale: str | None = None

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
              retarget_scale="additive"),
    MetricDef("gbw_hz", "GBW", "gbw_min_hz", True, "MHz", 1e-6,
              retarget_scale="ratio"),
    MetricDef("phase_margin_deg", "Phase margin", "phase_margin_min_deg", True, "°",
              retarget_scale="additive"),
    MetricDef("slew_rate_vps", "Slew rate", "slew_rate_min_vps", True, "V/µs", 1e-6,
              retarget_scale="ratio"),
    MetricDef("power_w", "Quiescent power", "power_max_w", False, "mW", 1e3),
    MetricDef("cmrr_db", "CMRR", "cmrr_min_db", True, "dB",
              retarget_scale="additive"),
    MetricDef("psrr_db", "PSRR+", "psrr_min_db", True, "dB"),
    MetricDef("output_swing_max_v", "Output swing max", "output_swing_max_v", True, "V",
              retarget_scale="additive"),
    MetricDef("output_swing_min_v", "Output swing min", "output_swing_min_v", False, "V",
              retarget_scale="additive"),
)

#: :data:`OPAMP_METRICS` by key.
OPAMP_METRIC: dict[str, MetricDef] = {m.key: m for m in OPAMP_METRICS}


def normalized_margins(measured: dict[str, float | None],
                       spec: SizingSpec) -> dict[str, float]:
    """The normalised margin of every constrained metric that was measured.

    This is the margin the designer accepts a circuit by, and the one the
    retarget loop judges each round by.

    :param measured: metric key -> value, as
        :func:`~circuitgenome.sizer.verify.simulate.simulate_metrics` returns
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


@dataclass
class TransistorSizing:
    r"""Sizing result for a single transistor.

    :param ref: Device reference in the netlist (e.g. ``"m1_input_pair"``).
    :param w_um: Gate width in µm -- the device's *total* width.
    :param l_um: Gate length in µm.
    :param ids_a: Quiescent drain-source current in A.
    :param vgs_v: Quiescent gate-source voltage in V.
    :param vds_sat_v: Minimum \|VDS\| for saturation in V.
    :param fingers: Parallel devices the netlist builds ``w_um`` from, each
        ``w_um / fingers`` wide -- more than one only when the total is wider
        than the PDK's widest single device (``tech.width.max``).
    """
    ref: str
    w_um: float
    l_um: float
    ids_a: float
    vgs_v: float
    vds_sat_v: float
    fingers: int = 1


@dataclass
class SizingResult:
    """Output of :func:`~circuitgenome.sizer.sizer.size_circuit`.

    :param transistors: Per-transistor sizing keyed by device reference.
    :param resistors: Sized resistor values in ohms, keyed by device
        reference (e.g. ``{"r1_load": 1.06e5}``). Empty when there are no
        sized resistors.
    :param capacitors: Sized compensation-capacitor values in farads, keyed by
        device reference (e.g. ``{"c1_comp1_p": 2.1e-12, "c1_comp2_p": 8e-13}``).
        Every capacitor in a recognised ``comp2*`` slot gets the inner-loop cap
        Cc2 (Cc1 when none was planned); every other ``comp*`` capacitor gets the
        outer Miller cap Cc1. Empty for an uncompensated (single-stage) circuit.
    :param metrics: **Predicted** performance metrics, e.g.
        ``{"gain_db": 90.1, "gbw_hz": 3.0e6, ...}``, keyed as
        :data:`OPAMP_METRICS` lists them — computed from the device
        model (square-law or gm/Id LUT), never from a circuit
        simulation. SPICE-measured metrics come from
        :func:`~circuitgenome.sizer.verify.simulate.simulate_metrics` as a
        separate dict.  Note ``gain_db`` is an **un-derated single-point upper
        bound** — the naive per-stage cascade product with no efficiency derate
        — so it over-estimates multi-stage DC gain and is not open-loop-measurable
        above the ceiling flagged by ``open_loop_gain_measurable`` (see
        :data:`~circuitgenome.sizer.physics.evaluate.closed_forms.OPEN_LOOP_GAIN_CEILING_DB`).
    :param margins: Safety margin for each constrained spec, keyed like
        ``metrics`` and in the metric's own unit: ``predicted − limit`` for a
        minimum spec, ``limit − predicted`` for a maximum spec (e.g. a 65° phase
        margin against a 60° floor gives ``5.0``). Values ``>= 0`` mean the spec
        is met; unconstrained specs have no entry.
    :param solver_status: How the sizing was obtained, and whether it succeeded:

        * ``"GMID"`` — gm/Id path; sized procedurally from the LUT, no solver
          involved. Always a success.
        * ``"OPTIMAL"`` / ``"FEASIBLE"`` — square-law path; OR-Tools CP-SAT found
          the best / a valid grid assignment.
        * ``"INFEASIBLE"`` / ``"UNKNOWN"`` / ``"MODEL_INVALID"`` — square-law path;
          CP-SAT found no assignment (proven impossible / time limit hit / model
          malformed). ``transistors`` is then empty.
    :param bias_feasible: ``False`` when the gm/Id DC operating-point check finds
        a current source that cannot stay saturated (e.g. a cascode tail with no
        headroom) — the assumed bias current won't flow, so the frequency-domain
        metrics are optimistic. Always ``True`` for the square-law path.
    :param open_loop_gain_measurable: ``False`` when the predicted ``gain_db``
        exceeds the open-loop-bench ceiling, ``20·log10(GBW / 1 mHz)`` of the
        predicted GBW capped at the bench's ≈ 212 dB DC-loop limit (see
        :func:`~circuitgenome.sizer.physics.evaluate.closed_forms.open_loop_gain_measurable`)
        — the open-loop AC bench cannot read a DC gain that high (its first
        sweep point no longer sits below the dominant pole), so the measured
        gain/GBW/PM are not comparable with the prediction. This
        is an **advisory** signal (parallel to ``bias_feasible``): the metrics
        are still reported and SPICE remains the authority — consumers should
        deprioritise, not prune, on it.
    :param warnings: Advisory messages, e.g. a likely ``--topology``/netlist
        mismatch. Empty when the netlist cleanly matches the topology.
    """
    # sized components: device ref -> value
    transistors: dict[str, TransistorSizing]
    resistors: dict[str, float]
    capacitors: dict[str, float]
    # predicted performance
    metrics: dict[str, float]
    margins: dict[str, float]
    solver_status: str
    # advisory flags (False => predicted metrics are optimistic)
    bias_feasible: bool = True
    open_loop_gain_measurable: bool = True
    # advisory messages
    warnings: list[str] = field(default_factory=list)
