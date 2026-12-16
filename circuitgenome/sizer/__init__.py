"""
Initial Sizing module (Layer 3).

Computes transistor W/L values that satisfy a performance specification:
from a gm/Id lookup table for a technology that ships one, and with OR-Tools
CP-SAT over the discrete geometry grid for the built-in ``generic`` one.
:doc:`/api/sizer/layout` shows how the package is laid out.

Typical usage::

    from circuitgenome.sizer import size_circuit, load_tech, SizingSpec

    tech = load_tech()                         # built-in generic config
    spec = SizingSpec(
        vdd=5.0, vss=0.0, ibias=10e-6, cl=20e-12,
        gain_min_db=80, gbw_min_hz=2.5e6,
        phase_margin_min_deg=60, slew_rate_min_vps=3.5e6,
    )
    result = size_circuit(parsed, sr_result, fbr_result, topology, tech, spec)
    for ref, s in result.transistors.items():
        print(f"{ref}: W={s.w_um}µm  L={s.l_um}µm")

The sized design is verified against ngspice through the same interface::

    from circuitgenome.sizer import ngspice_available, simulate_metrics

    if ngspice_available():
        measured = simulate_metrics(netlist_text, result, tech, spec)

A sizing whose measurement misses the spec can be sized again at corrected
targets with :func:`~.retarget.retarget_and_resize`, or searched over the
sizer's design knobs with :func:`~.knob_search.knob_search`.  For one chosen
circuit, :func:`~.optimize.optimize_knobs` searches the same knobs for its
best design by one objective.

An LDO from ``synthesize(circuit_type="ldo")`` is sized by
:func:`~.ldo.sizer.size_ldo` to an :class:`~.ldo.models.LdoSpec` and measured
by :func:`~.ldo.verify.simulate_ldo` (:mod:`~circuitgenome.sizer.ldo`).  A
StrongARM comparator from ``synthesize(circuit_type="comparator")`` is sized by
:func:`~.comparator.sizer.size_comparator` to a
:class:`~.comparator.models.ComparatorSpec` and measured by
:func:`~.comparator.verify.simulate_comparator`
(:mod:`~circuitgenome.sizer.comparator`), and a current-starved ring from
``synthesize(circuit_type="vco")`` by :func:`~.vco.sizer.size_vco` to a
:class:`~.vco.models.VcoSpec` and measured by :func:`~.vco.verify.simulate_vco`
(:mod:`~circuitgenome.sizer.vco`).  An active filter from
``synthesize(circuit_type="filter")`` is sized by
:func:`~.filter.sizer.size_filter` to a :class:`~.filter.models.FilterSpec`
and measured by :func:`~.filter.verify.simulate_filter`
(:mod:`~circuitgenome.sizer.filter`).  A bandgap reference from
``synthesize(circuit_type="bandgap")`` is sized by
:func:`~.bandgap.sizer.size_bandgap` to a
:class:`~.bandgap.models.BandgapSpec` and measured by
:func:`~.bandgap.verify.simulate_bandgap`
(:mod:`~circuitgenome.sizer.bandgap`).  A charge pump from
``synthesize(circuit_type="charge_pump")`` is sized by
:func:`~.charge_pump.sizer.size_charge_pump` to a
:class:`~.charge_pump.models.ChargePumpSpec` and measured by
:func:`~.charge_pump.verify.simulate_charge_pump`
(:mod:`~circuitgenome.sizer.charge_pump`).  A sample-and-hold from
``synthesize(circuit_type="sample_hold")`` is sized by
:func:`~.sample_hold.sizer.size_sample_hold` to a
:class:`~.sample_hold.models.SampleHoldSpec` and measured by
:func:`~.sample_hold.verify.simulate_sample_hold`
(:mod:`~circuitgenome.sizer.sample_hold`).
"""
from .loader import load_tech
from .models import MetricDef, SizingResult, TechParams, TransistorSizing, UnsupportedTechError
from .spice.netlist import pdk_netlist, sized_netlist
from .spice.ngspice import ngspice_available
from .opamp.loader import load_spec
from .opamp.models import (
    BEST_CRITERIA,
    OPAMP_METRIC,
    OPAMP_METRICS,
    SizingSpec,
    analytic_gain_gate,
    normalized_margins,
    worst_margin,
)
from .opamp.verify import bias_verdict, check_bias_soundness, simulate_metrics
from .opamp.sizer import size_circuit
from .opamp.retarget import retarget_and_resize
from .opamp.knob_search import KnobSearchResult, knob_search, require_scikit_learn
from .opamp.optimize import OptimizeResult, describe_point, optimize_knobs, require_pycma
from .ldo import LDO_METRICS, LdoSpec, load_ldo_spec, simulate_ldo, size_ldo
from .comparator import (
    COMPARATOR_METRICS,
    ComparatorSpec,
    load_comparator_spec,
    simulate_comparator,
    size_comparator,
)
from .vco import VCO_METRICS, VcoSpec, load_vco_spec, simulate_vco, size_vco
from .filter import FILTER_METRICS, FilterSpec, load_filter_spec, simulate_filter, size_filter
from .bandgap import (
    BANDGAP_METRICS,
    BandgapSpec,
    load_bandgap_spec,
    simulate_bandgap,
    size_bandgap,
)
from .charge_pump import (
    CHARGE_PUMP_METRICS,
    ChargePumpSpec,
    load_charge_pump_spec,
    simulate_charge_pump,
    size_charge_pump,
)
from .sample_hold import (
    SAMPLE_HOLD_METRICS,
    SampleHoldSpec,
    load_sample_hold_spec,
    simulate_sample_hold,
    size_sample_hold,
)

__all__ = [
    "load_spec",
    "load_tech",
    "size_circuit",
    "retarget_and_resize",
    "knob_search",
    "KnobSearchResult",
    "require_scikit_learn",
    "optimize_knobs",
    "OptimizeResult",
    "require_pycma",
    "describe_point",
    "bias_verdict",
    "check_bias_soundness",
    "ngspice_available",
    "pdk_netlist",
    "simulate_metrics",
    "sized_netlist",
    "MetricDef",
    "BEST_CRITERIA",
    "OPAMP_METRIC",
    "OPAMP_METRICS",
    "normalized_margins",
    "worst_margin",
    "analytic_gain_gate",
    "SizingResult",
    "SizingSpec",
    "TechParams",
    "TransistorSizing",
    "UnsupportedTechError",
    "size_ldo",
    "simulate_ldo",
    "load_ldo_spec",
    "LdoSpec",
    "LDO_METRICS",
    "size_comparator",
    "simulate_comparator",
    "load_comparator_spec",
    "ComparatorSpec",
    "COMPARATOR_METRICS",
    "size_vco",
    "simulate_vco",
    "load_vco_spec",
    "VcoSpec",
    "VCO_METRICS",
    "size_filter",
    "simulate_filter",
    "load_filter_spec",
    "FilterSpec",
    "FILTER_METRICS",
    "size_bandgap",
    "simulate_bandgap",
    "load_bandgap_spec",
    "BandgapSpec",
    "BANDGAP_METRICS",
    "size_charge_pump",
    "simulate_charge_pump",
    "load_charge_pump_spec",
    "ChargePumpSpec",
    "CHARGE_PUMP_METRICS",
    "size_sample_hold",
    "simulate_sample_hold",
    "load_sample_hold_spec",
    "SampleHoldSpec",
    "SAMPLE_HOLD_METRICS",
]
