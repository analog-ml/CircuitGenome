"""Circuit types: what the designer needs to know to design each kind of circuit.

A **circuit type** is a family of circuits the synthesizer builds and the
sizer sizes: the op-amp, the LDO, the comparator, the VCO, the active
filter, the bandgap reference, the charge pump, the sample-and-hold.  :class:`CircuitType` holds what a design
run needs of one: how its spec is loaded and checked, its metric table, the
criteria its best designs are ranked by, and how one candidate is sized,
measured and judged.  :data:`CIRCUIT_TYPES` lists them by name, the same names
as the synthesizer's :data:`~circuitgenome.synthesizer.loader.CIRCUIT_TYPE_FILES`,
and :func:`type_of` finds a template's type.

The record holds only what every type needs; it was drawn from the op-amp
and the LDO, and the comparator, the VCO, the active filter, the bandgap
reference, the charge pump and the sample-and-hold fit it unchanged.  The retarget loop and the
knob search stay outside it, as options :func:`~.designer.design`
takes, both for op-amps and LDOs.  Docs: ``docs/adr/0003-circuit-types-are-records-drawn-from-two-cases.md``.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from ..sizer import OPAMP_METRICS, BEST_CRITERIA, SizingSpec, load_spec
from ..sizer.bandgap import (
    BANDGAP_BEST_CRITERIA,
    BANDGAP_METRICS,
    BandgapSpec,
    load_bandgap_spec,
)
from ..sizer.charge_pump import (
    CHARGE_PUMP_BEST_CRITERIA,
    CHARGE_PUMP_METRICS,
    ChargePumpSpec,
    load_charge_pump_spec,
)
from ..sizer.comparator import (
    COMPARATOR_BEST_CRITERIA,
    COMPARATOR_METRICS,
    ComparatorSpec,
    load_comparator_spec,
)
from ..sizer.filter import FILTER_BEST_CRITERIA, FILTER_METRICS, FilterSpec, load_filter_spec
from ..sizer.filter.network import template_is_highpass
from ..sizer.ldo import LDO_BEST_CRITERIA, LDO_METRICS, LdoSpec, load_ldo_spec
from ..sizer.models import MetricDef
from ..sizer.sample_hold import (
    SAMPLE_HOLD_BEST_CRITERIA,
    SAMPLE_HOLD_METRICS,
    SampleHoldSpec,
    load_sample_hold_spec,
)
from ..sizer.vco import VCO_BEST_CRITERIA, VCO_METRICS, VcoSpec, load_vco_spec
from ..synthesizer.loader import load_circuit_type
from .designer import (
    _evaluate_bandgap,
    _evaluate_charge_pump,
    _evaluate_sample_hold,
    _evaluate_candidate,
    _evaluate_comparator,
    _evaluate_filter,
    _evaluate_ldo,
    _evaluate_vco,
)


@dataclass(frozen=True)
class CircuitType:
    """What the designer needs to know to design one circuit type.

    :param name: the type's name, a key of the synthesizer's
        :data:`~circuitgenome.synthesizer.loader.CIRCUIT_TYPE_FILES`, which
        says where its templates and module variants are.
    :param load_spec: reads the type's spec from a YAML file.
    :param spec_class: the type's spec class.
    :param metrics: the type's metric table: what its benches measure and its
        spec bounds.
    :param best_criteria: the criteria a run ranks its accepted designs by:
        name -> ``(metric key, or None for most_robust; whether larger is
        better)``.
    :param evaluate: sizes, measures and judges one candidate: called with
        ``(item, topology=, tech=, spec=)`` and returning the designer's
        outcome.  A module-level function, so a worker process can run it.
    :param suits: whether a template can be designed to a spec at all,
        called with ``(template, spec)``.  A run over every template of the
        type leaves out the ones that cannot; every template suits by
        default.
    """
    name: str
    load_spec: Callable[[str | Path], object]
    spec_class: type
    metrics: tuple[MetricDef, ...]
    best_criteria: dict[str, tuple[str | None, bool]]
    evaluate: Callable
    suits: Callable[[object, object], bool] = lambda template, spec: True

    def spec_for(self, spec) -> object:
        """The spec a run of this type designs to.

        :param spec: a spec object, or the path of its YAML file.
        :returns: the spec, loaded when given as a path.
        :raises ValueError: when the spec object is another type's, or the
            file does not hold this type's spec.
        """
        if isinstance(spec, (str, Path)):
            try:
                return self.load_spec(spec)
            except TypeError as e:          # the spec class's missing fields
                raise ValueError(f"{spec} is not a '{self.name}' spec: {e}") from e
        if not isinstance(spec, self.spec_class):
            raise ValueError(f"a '{self.name}' run needs a {self.spec_class.__name__}, "
                             f"not a {type(spec).__name__}")
        return spec


#: Every circuit type the designer can design, by name.
CIRCUIT_TYPES: dict[str, CircuitType] = {
    "opamp": CircuitType("opamp", load_spec, SizingSpec, OPAMP_METRICS, BEST_CRITERIA,
                         _evaluate_candidate),
    "ldo": CircuitType("ldo", load_ldo_spec, LdoSpec, LDO_METRICS, LDO_BEST_CRITERIA,
                       _evaluate_ldo),
    "comparator": CircuitType("comparator", load_comparator_spec, ComparatorSpec,
                              COMPARATOR_METRICS, COMPARATOR_BEST_CRITERIA,
                              _evaluate_comparator),
    "vco": CircuitType("vco", load_vco_spec, VcoSpec, VCO_METRICS, VCO_BEST_CRITERIA,
                       _evaluate_vco),
    # A filter template is a low-pass or a high-pass; the spec says which.
    "filter": CircuitType("filter", load_filter_spec, FilterSpec, FILTER_METRICS,
                          FILTER_BEST_CRITERIA, _evaluate_filter,
                          suits=lambda template, spec:
                              template_is_highpass(template) == spec.highpass),
    "bandgap": CircuitType("bandgap", load_bandgap_spec, BandgapSpec, BANDGAP_METRICS,
                           BANDGAP_BEST_CRITERIA, _evaluate_bandgap),
    "charge_pump": CircuitType("charge_pump", load_charge_pump_spec, ChargePumpSpec,
                               CHARGE_PUMP_METRICS, CHARGE_PUMP_BEST_CRITERIA,
                               _evaluate_charge_pump),
    "sample_hold": CircuitType("sample_hold", load_sample_hold_spec, SampleHoldSpec,
                               SAMPLE_HOLD_METRICS, SAMPLE_HOLD_BEST_CRITERIA,
                               _evaluate_sample_hold),
}


def type_of(template: str) -> CircuitType:
    """The circuit type a template belongs to.

    :param template: a topology template's name.
    :returns: its circuit type.
    :raises ValueError: when no circuit type has a template of that name.
    """
    for ctype in CIRCUIT_TYPES.values():
        if any(t.name == template for t in load_circuit_type(ctype.name)[1]):
            return ctype
    known = sorted(t.name for name in CIRCUIT_TYPES for t in load_circuit_type(name)[1])
    raise ValueError(f"unknown template(s): {template} — available: {', '.join(known)}")


def require_opamp_template(template: str) -> None:
    """Refuse a template that cannot be sized from a netlist.

    Sizing from a netlist (``size``, ``optimize``, ``recognize``) starts from
    the recognizer, which knows the op-amp's blocks only: an LDO, a
    comparator, a VCO, an active filter, a bandgap reference, a charge pump
    or a sample-and-hold is sized from its synthesized circuit, by a design
    run.

    :param template: a topology template's name; an unknown one passes, for
        the caller's own lookup to report.
    :raises ValueError: when the template belongs to another circuit type.
    """
    try:
        ctype = type_of(template)
    except ValueError:
        return
    if ctype.name != "opamp":
        raise ValueError(
            f"'{template}' is a '{ctype.name}' template; sizing it from a netlist "
            f"needs its recognizer, not yet built — use "
            f"`circuitgenome design --topology {template}`")
