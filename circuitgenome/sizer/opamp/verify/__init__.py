"""ngspice verification of a *sized* design.

Re-simulates a *sized* circuit (W/L from
:class:`~circuitgenome.sizer.models.SizingResult`) in ngspice using the
**same technology** as initial sizing, to cross-check the closed-form metrics
from ``evaluate_metrics``.  For the card-less ``generic`` tech a square-law model
is synthesised from ``mu_cox``/``vth``/``lam`` (so SPICE ≈ the analytical
square-law formulas); for PTM nodes the BSIM4 ``.pm`` card is included (so the
delta reflects the square-law-vs-device gap).

This is **best-effort verification**, not sign-off: each metric is measured by
an independent testbench and any that fails to converge/parse returns ``None``
(printed as ``n/a``) instead of raising.

This is a peer of the sizers, not a dependency of them: it consumes a
:class:`~circuitgenome.sizer.models.SizingResult` rather than helping to produce one, and neither
sizing pipeline imports it.  Its consumers are the CLI and the designer, which
reach it through the sizer's own interface (``from circuitgenome.sizer import
simulate_metrics``).

Package layout:
    :mod:`.rig` — port classification, the shared testbench rig and feedback networks
    :mod:`.benches` — per-metric testbenches, one module each
    :mod:`.op` — operating-point reading + DC bias-soundness verdict
    :mod:`.simulate` — the :func:`simulate_metrics` entry point

Writing the sized netlist and running ngspice know no circuit type; they are
in :mod:`circuitgenome.sizer.spice`.
"""
from .op import bias_verdict, check_bias_soundness, read_op_operating_point
from .simulate import simulate_metrics

__all__ = [
    "bias_verdict",
    "check_bias_soundness",
    "read_op_operating_point",
    "simulate_metrics",
]
