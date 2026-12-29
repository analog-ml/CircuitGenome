"""
Data models for the Initial Sizing module (Layer 3).

All structures are plain dataclasses that can be freely inspected or passed
between pipeline stages.  These are the ones any circuit type shares: the
technology, one transistor's sizing, a sizing's result, the form of a
metric definition (:class:`MetricDef`), the margin rules a measurement is
judged by (:func:`normalized_margins`, :func:`worst_margin`) and how a spec
file's numbers are read (:func:`read_spec_numbers`).  Each circuit type's spec
and table of metric definitions are in its own package:
:mod:`circuitgenome.sizer.opamp.models`, :mod:`circuitgenome.sizer.ldo.models`.
"""
from __future__ import annotations
import math
from dataclasses import dataclass, field


class UnsupportedTechError(ValueError):
    """Raised when a technology cannot be sized by the requested method.

    Raised when a PTM/SPICE-model node has no gm/Id LUT: such nodes must use
    the gm/Id pipeline, and the analytical (square-law) sizer is not a valid
    fallback for them.  The other circuit types' sizers raise it for a
    technology without a table they need (gm/Id, I–V or PNP).
    """


@dataclass(frozen=True)
class MismatchParams:
    """How well two identical transistors of one polarity match: Pelgrom's
    area rule for the threshold voltage.

    Two devices drawn the same differ in threshold by a random amount whose
    standard deviation falls with the square root of the gate area:
    ``σ(ΔVth) = a_vt / √((W + dw_um)·(L + dl_um))``.

    :param a_vt: Pelgrom's threshold coefficient ``A_VT`` in V·µm.
    :param dw_um: What the PDK's mismatch model adds to the drawn width, in
        µm, before taking the area.
    :param dl_um: What it adds to the drawn length, in µm; negative when the
        matching length is shorter than the drawn one.
    """
    a_vt: float
    dw_um: float = 0.0
    dl_um: float = 0.0

    def sigma_delta_vth(self, w_um: float, l_um: float) -> float:
        """The standard deviation of the threshold difference between two
        identical devices.

        :param w_um: each device's drawn width in µm.
        :param l_um: each device's drawn length in µm.
        :returns: ``σ(ΔVth)`` in V.
        """
        return self.a_vt / math.sqrt((w_um + self.dw_um) * (l_um + self.dl_um))

    def width_for_sigma(self, sigma_v: float, l_um: float) -> float:
        """The drawn width at which two identical devices match to ``sigma_v``:
        :meth:`sigma_delta_vth` solved for the width.

        :param sigma_v: the target ``σ(ΔVth)`` in V.
        :param l_um: each device's drawn length in µm.
        :returns: the width in µm.
        """
        return (self.a_vt / sigma_v) ** 2 / (l_um + self.dl_um) - self.dw_um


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
        at a mid-supply drain voltage. The op-amp's open-loop model reads
        it for a stage's output behind an output buffer (issue #266) and for
        a cascode node, and the comparator and VCO sizers for their nodes.
        ``None`` when the tech YAML omits it: drain capacitance is then not
        modelled.
    :param mismatch: How well two of these devices match
        (:class:`MismatchParams`), read from the PDK's mismatch model. Only
        the comparator's offset prediction reads it (issue #424). ``None``
        when the tech YAML omits it.
    """
    vth: float | None = None
    mu_cox: float | None = None
    lam: float | None = None
    gamma: float = 0.0
    phi: float = 0.7
    cox: float | None = None
    cdb: float | None = None
    mismatch: MismatchParams | None = None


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
        """Snap ``x`` to ``step``, clamped to ``[min, max]``.

        :param x: The value to snap, in the grid's unit (µm for W/L, pF
            for cap).
        :returns: The nearest multiple of ``step``, no lower than ``min``
            and no higher than ``max``.
        """
        v = round(x / self.step) * self.step
        return float(min(max(v, self.min), self.max))

    def snap_total(self, x: float) -> float:
        """Snap a *total* width ``x`` to ``step``, floored at ``min`` but not
        capped: the netlist splits one past ``max`` into parallel fingers of
        at most ``max`` each (:attr:`TransistorSizing.fingers`).

        :param x: The total width in µm.
        :returns: The nearest multiple of ``step`` in µm, no lower than
            ``min``.
        """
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
    :param bjt_corners: The library section that holds the bipolar models at
        each corner, by corner name (GF180: ``typical`` → ``bjt_typical``).
        A deck loads it beside the corner's own section only when its
        circuit has a bipolar transistor.  Empty when the PDK's vendored
        files have none.
    """
    file: str
    corner: str = "typical"
    design: str | None = None
    corners: list[str] = field(default_factory=list)
    mismatch_switch: str | None = None
    bjt_corners: dict[str, str] = field(default_factory=dict)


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
    :param iv_table: Optional path (relative to the config dir, or absolute) to
        a committed large-signal I–V table (``*_iv.npz`` from
        ``scripts/extract_tech.py --iv``): ``Id/W`` over ``Vgs`` × ``Vds``, for
        switches and devices outside the gm/Id table's range.
    :param bjt_table: Optional path (relative to the config dir, or absolute)
        to a committed table of the technology's unit PNP (``*_bjt.npz`` from
        ``scripts/extract_tech.py --bjt``): its emitter-base voltage over
        emitter current × temperature
        (:mod:`~circuitgenome.sizer.devices.bjt_table`).
    :param spice_lib: Optional :class:`SpiceLib` for a corner-based foundry PDK.
        Mutually exclusive with ``spice_model``.
    :param device_map: Optional mapping from the generic device type
        (``"nmos"``/``"pmos"``, and ``"pnp"`` for a technology with a unit
        PNP) to the PDK subcircuit name (e.g. ``"nmos_3p3"``).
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
    iv_table: str | None = None
    bjt_table: str | None = None
    spice_lib: SpiceLib | None = None
    device_map: dict[str, str] | None = None
    device_handle: dict[str, str] | None = None
    wl_units: str = "m"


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
    """Output of :func:`~circuitgenome.sizer.opamp.sizer.size_circuit`.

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
        :data:`~circuitgenome.sizer.opamp.models.OPAMP_METRICS` lists them —
        computed from the device model (square-law or gm/Id LUT), never from a
        circuit simulation. SPICE-measured metrics come from
        :func:`~circuitgenome.sizer.opamp.verify.simulate.simulate_metrics` as a
        separate dict.  Note ``gain_db`` is an **un-derated single-point upper
        bound** — the naive per-stage cascade product with no efficiency derate
        — so it over-estimates multi-stage DC gain and is not open-loop-measurable
        above the ceiling flagged by ``open_loop_gain_measurable`` (see
        :data:`~circuitgenome.sizer.opamp.physics.evaluate.closed_forms.OPEN_LOOP_GAIN_CEILING_DB`).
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
        metrics are optimistic.  Also ``False`` when the op-amp sizer's
        open-loop model finds the loop unstable
        (:func:`~circuitgenome.sizer.opamp.gmid.pipeline.check_loop_stability`).
        Always ``True`` for the square-law path.
    :param open_loop_gain_measurable: ``False`` when the predicted ``gain_db``
        exceeds the open-loop-bench ceiling, ``20·log10(GBW / 1 mHz)`` of the
        predicted GBW capped at the bench's ≈ 212 dB DC-loop limit (see
        :func:`~circuitgenome.sizer.opamp.physics.evaluate.closed_forms.open_loop_gain_measurable`)
        — the open-loop AC bench cannot read a DC gain that high (its first
        sweep point no longer sits below the dominant pole), so the measured
        gain/GBW/PM are not comparable with the prediction. This
        is an **advisory** signal (parallel to ``bias_feasible``): the metrics
        are still reported and SPICE remains the authority — consumers should
        deprioritise, not prune, on it.
    :param warnings: Advisory messages, e.g. a likely ``--topology``/netlist
        mismatch. Empty when the netlist cleanly matches the topology.
    :param ibias_a: The bias current in A the sizing was done at, when the
        sizer chose it rather than taking the spec's: the LDO sizer raises its
        error amplifier's bias current until the loop's phase margin meets
        the spec (:func:`~circuitgenome.sizer.ldo.sizer.size_ldo`).  A
        testbench must then bias the circuit at this current.  ``None`` means
        the spec's ``ibias``.
    :param bjt_counts: How many unit bipolar transistors each one in the
        netlist stands for, in parallel, keyed by device reference (e.g.
        ``{"q2_core": 8}``).  A foundry PNP has a fixed shape, so its size is
        a count.  One left out is a single device.  Empty for a circuit
        without bipolar transistors.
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
    # the bias current the sizer chose, when it is not the spec's
    ibias_a: float | None = None
    # bipolar transistors: device ref -> unit devices in parallel
    bjt_counts: dict[str, int] = field(default_factory=dict)


@dataclass(frozen=True)
class MetricDef:
    """One performance metric: its key, the spec field that constrains it and
    how a report shows it.

    :param key: the metric's key in ``SizingResult.metrics``, in the dict a
        circuit type's benches return and in every margins dict, e.g.
        ``"gbw_hz"``.
    :param label: its name in a report, e.g. ``"GBW"``.
    :param spec_field: the field of the circuit type's spec that constrains
        it (:class:`~circuitgenome.sizer.opamp.models.SizingSpec`,
        :class:`~circuitgenome.sizer.ldo.models.LdoSpec`), e.g.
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

    def margin(self, value: float, spec) -> float | None:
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

    def normalized_margin(self, value: float, spec) -> float | None:
        """:meth:`margin` as a fraction of the limit, so margins of different
        metrics compare: ``0.02`` clears the spec by 2 %.

        :param value: the metric, predicted or measured, in SI units.
        :param spec: the spec to hold it against.
        :returns: the margin divided by the size of the limit (by 1 when the
            limit is 0); ``None`` when the spec does not constrain this metric.
        """
        raw = self.margin(value, spec)
        return None if raw is None else raw / self._margin_unit(spec)

    def value_at_margin(self, normalized: float, spec) -> float:
        """The value whose :meth:`normalized_margin` is ``normalized``.

        :param normalized: a normalised margin, e.g. ``0.02``.
        :param spec: the spec; it must constrain this metric.
        :returns: the metric value, in SI units: above the limit for a floor
            and below it for a ceiling when ``normalized`` is positive.
        """
        side = 1.0 if self.is_min else -1.0
        return getattr(spec, self.spec_field) + side * normalized * self._margin_unit(spec)

    def _margin_unit(self, spec) -> float:
        """What a normalised margin of 1 is worth in the metric's own unit.

        :param spec: the spec; it must constrain this metric.
        :returns: the size of the limit, or 1 when the limit is 0.
        """
        return abs(getattr(spec, self.spec_field)) or 1.0


def read_spec_numbers(data: dict, spec_class: type) -> dict:
    """Turn the numbers a spec file holds as text into numbers.

    YAML 1.1 reads an exponent as a number only when it follows a decimal
    point and carries a sign, so ``20e-6`` and ``1.0e8`` load as text.

    :param data: the spec file's keys and values; each key is a field of
        ``spec_class``.
    :param spec_class: the circuit type's spec dataclass.  A field it
        declares as ``str`` keeps its text.
    :returns: a copy of ``data`` with every other text value as a float; a
        value that is not text is unchanged.
    :raises ValueError: when a text value of a numeric field is not a number
        (``20uA``, say).
    """
    numbers = dict(data)
    for key, value in data.items():
        if isinstance(value, str) and spec_class.__dataclass_fields__[key].type != "str":
            try:
                numbers[key] = float(value)
            except ValueError:
                raise ValueError(f"{key} must be a number, got {value!r}") from None
    return numbers


def normalized_margins(measured: dict[str, float | None], spec,
                       metrics: tuple[MetricDef, ...]) -> dict[str, float]:
    """The normalised margin of every constrained metric that was measured.

    This is the margin the designer accepts a circuit by.

    :param measured: metric key -> value; ``None`` for a metric that could not
        be measured.
    :param spec: the spec to hold the metrics against; each metric reads its
        ``spec_field`` from it.
    :param metrics: the circuit type's metric table.
    :returns: metric key -> :meth:`MetricDef.normalized_margin`, in table
        order; a metric the spec does not constrain, or that was not measured,
        has no entry (it is unverified, not failed).
    """
    out: dict[str, float] = {}
    for metric in metrics:
        value = measured.get(metric.key)
        if value is None or getattr(spec, metric.spec_field) is None:
            continue
        out[metric.key] = metric.normalized_margin(value, spec)
    return out


def worst_margin(measured: dict[str, float | None], spec,
                 metrics: tuple[MetricDef, ...]) -> float:
    """The worst normalised margin of a measurement: the one number a circuit
    is accepted by.

    It is at least 0 exactly when the designer accepts the circuit: every
    metric the spec constrains was measured and clears its limit.

    :param measured: metric key -> value; ``None`` for a metric that could not
        be measured.
    :param spec: the spec to hold the metrics against.
    :param metrics: the circuit type's metric table.
    :returns: the smallest of :func:`normalized_margins`; ``-inf`` when a
        constrained metric was not measured, since the designer cannot accept
        the circuit then, and ``inf`` when the spec constrains nothing.
    """
    margins = normalized_margins(measured, spec, metrics)
    constrained = sum(getattr(spec, m.spec_field) is not None for m in metrics)
    if len(margins) < constrained:
        return -math.inf
    return min(margins.values(), default=math.inf)
