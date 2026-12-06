"""Designer module (Layer 4): spec-driven synthesis + sizing + verification.

:func:`design` chains the three lower layers end to end: enumerate every valid
circuit for the chosen template(s), size each with the gm/Id sizer, keep the
circuits whose ngspice-measured metrics meet the target spec, export the
survivors as sized flat SPICE netlists, and return a
:class:`~.models.DesignReport` with per-template statistics and the best
design points.

Typical usage::

    from circuitgenome.designer import design

    report = design("spec_gf180.yaml", "designs/",
                    templates=["two_stage_opamp_single_ended"],
                    limit=100, workers=4, progress=print)
    print(len(report.solutions), "designs meet the spec")

:func:`~.single_circuit.optimize` is single-circuit mode: it searches one circuit's
design knobs for its best design and exports that design the same way.
"""
from .designer import design
from .models import DesignReport, DesignSolution, TemplateStats
from .single_circuit import optimize

__all__ = [
    "design",
    "optimize",
    "DesignReport",
    "DesignSolution",
    "TemplateStats",
]
