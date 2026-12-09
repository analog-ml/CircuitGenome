"""Data models for the Designer module (Layer 4).

Plain dataclasses — they carry no logic and serialize straight into the
``report.json`` the designer writes next to the exported netlists.
"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class DesignSolution:
    """One accepted design: a synthesized circuit whose sized, SPICE-measured
    performance meets every measurable spec.

    :param name: enumeration name (``circuit_0007``), matching the index the
        synthesizer CLI would assign, so solutions cross-reference
        ``cg synthesize`` output.
    :param topology: the :class:`~circuitgenome.synthesizer.models.TopologyTemplate` name.
    :param variants: slot name → chosen module-variant name.
    :param metrics: ngspice-measured metrics, keyed by the circuit type's
        metric table (an op-amp's ``gain_db``, ``gbw_hz``, …; an LDO's
        ``dropout_v``, ``loop_gain_db``, …); ``None`` when a measurement could
        not be extracted.
    :param margins: normalized margin per constrained+measured spec
        (``(meas − min)/min`` for min-specs, ``(max − meas)/max`` for
        max-specs); every value is ≥ 0 by construction.
    :param worst_margin: the smallest margin (``inf`` when no measured spec
        constrains this design) — the robustness ranking key.
    :param netlist_path: the sized flat SPICE netlist written for this design.
    :param notes: advisory lines from the measurement rig (e.g. why an
        unconstrained metric could not be extracted).
    :param retarget_rounds: how many retarget rounds the design took: 0 when
        its first sizing met the spec, or when the knob search found it.
    :param knob_search_sims: how many bench sets the knob search ran on it,
        its first sizing's not counted: 0 when the search did not run.
    :param ibias_a: the bias current in A the sized netlist must run at, when
        the sizer chose it (an LDO's error amplifier); ``None`` means the
        spec's ``ibias``.
    """
    name: str
    topology: str
    variants: dict[str, str]
    metrics: dict[str, float | None]
    margins: dict[str, float]
    worst_margin: float
    netlist_path: str
    notes: list[str] = field(default_factory=list)
    retarget_rounds: int = 0
    knob_search_sims: int = 0
    ibias_a: float | None = None


@dataclass
class TemplateStats:
    """Counts for one template's enumerate→size→verify run.

    ``enumerated`` counts the candidates actually evaluated (after ``limit``);
    the rejection counters partition ``enumerated − accepted`` by the pipeline
    stage that rejected the circuit.  ``rejection_reasons`` histograms the
    per-candidate rejection details (numerals collapsed to ``#`` so identical
    failure classes aggregate), ordered most-common first.
    ``accepted_by_retarget`` counts the accepted circuits whose first sizing
    missed the spec and a retarget round fixed (always 0 unless ``design``
    ran with ``retarget_rounds``).  ``accepted_by_knob_search`` counts those
    the knob search fixed after the retarget loop did not (always 0 unless
    ``design`` ran with ``knob_search_budget``).
    """
    template: str
    enumerated: int = 0
    sizing_failed: int = 0     # solver found no sizing
    bias_infeasible: int = 0   # analytical or SPICE DC bias check rejected
    spec_failed: int = 0       # simulated, but missed ≥ 1 measured spec
    unverified: int = 0        # a constrained spec could not be SPICE-measured
    errors: int = 0            # unexpected per-circuit exceptions
    accepted: int = 0
    accepted_by_retarget: int = 0  # of accepted: only after a retarget round
    accepted_by_knob_search: int = 0  # of accepted: only after the knob search
    runtime_s: float = 0.0
    rejection_reasons: dict[str, int] = field(default_factory=dict)


@dataclass
class DesignReport:
    """Output of :func:`~circuitgenome.designer.design`.

    :param spec: echo of the target spec's fields (an op-amp's
        :class:`~circuitgenome.sizer.SizingSpec`, an LDO's
        :class:`~circuitgenome.sizer.ldo.models.LdoSpec`).
    :param tech: technology name the run sized and simulated against.
    :param circuit_type: the circuit type the run designed (``"opamp"``,
        ``"ldo"``): which metric table ``metrics`` and ``margins`` follow
        (:mod:`~circuitgenome.designer.circuit_types`).
    :param solutions: every accepted design, in enumeration order.
    :param stats: per-template counters, keyed by topology name.
    :param best_points: criterion → the winning solution among ``solutions``,
        by the circuit type's criteria (an op-amp's ``highest_gain``, …; an
        LDO's ``lowest_iq``, …; both have ``most_robust``).
    :param unverified_specs: constrained spec fields whose measurement came
        back ``None`` for at least one candidate (e.g. swing/slew on
        fully-differential topologies) — such candidates are **rejected** as
        ``unverified``; acceptance requires every constrained spec to be
        SPICE-measured and met.
    :param runtime_s: wall-clock time for the whole run.
    """
    spec: dict
    tech: str
    circuit_type: str = "opamp"
    solutions: list[DesignSolution] = field(default_factory=list)
    stats: dict[str, TemplateStats] = field(default_factory=dict)
    best_points: dict[str, DesignSolution] = field(default_factory=dict)
    unverified_specs: list[str] = field(default_factory=list)
    runtime_s: float = 0.0
