"""
Cross-slot compatibility filters for
:func:`~circuitgenome.synthesizer.synthesizer.enumerate_circuits`.

Each submodule owns one slot's rule for rejecting variant combinations that
assemble into a non-functional or duplicate circuit. Two shapes recur:

- **pure filters** (``polarity``, ``output``, ``load_branch``,
  ``stage_interface``, ``compensation``, ``symmetry``, ``pass_gate``,
  ``source_gate``, ``pump_branch``, ``wiring``) -- an ``is_*`` predicate that
  drops a combination before it is ever assembled.
- **filter + prune pairs** (``cmfb``, ``tail_current``, ``ring``) -- the
  filter collapses combinatorial duplication down to a single canonical
  variant, and the paired ``prune_*`` then empties a variant's ports/devices
  so it contributes no dead devices and stops "needing" its bias rail (see
  :func:`~circuitgenome.synthesizer.bias_construction.required_rail_kinds`).

Checks are either *structural* (they inspect real device-terminal references,
e.g. ``load_branch``, ``stage_interface``, ``compensation``) or *tag-based*
(they read declared fields from ``opamp_modules.yaml``, e.g. ``polarity``,
``cmfb``'s ``output_cardinality``). This package is the single import surface;
submodule layout is an internal detail.

**Every filter accepts a partial combination.**  The enumeration fills the
slots one at a time and asks the filters after each one, so that a choice no
later slot can rescue is dropped at once, with everything that would have
been built on it.  A filter is therefore also called with a ``variant_map``
that does not hold every slot yet, and must follow one rule: a slot the map
does not hold imposes no constraint.  A filter that returns ``False`` for a
partial map says that every way of filling the remaining slots is rejected
too.
"""
from __future__ import annotations

from .cmfb import (
    CANONICAL_CMFB_VARIANT,
    has_cm_control,
    is_cmfb_compatible,
    orient_cmfb,
    prune_cmfb,
)
from .compensation import is_compensation_compatible, stage_inversions
from .load_branch import is_load_branch_compatible, untapped_branch_is_dc_defined
from .output import is_output_type_compatible
from .pass_gate import is_pass_gate_buffer_compatible
from .polarity import is_combination_valid
from .pump_branch import is_pump_branch_valid
from .ring import is_ring_uniform, prune_vctrl_bias
from .source_gate import is_source_gate_reachable
from .symmetry import is_half_symmetric
from .stage_interface import (
    is_stage_interface_compatible,
    required_pair_type,
    signal_device_type,
)
from .tail_current import (
    CANONICAL_TAIL_CURRENT_VARIANT,
    is_tail_current_compatible,
    prune_tail_current,
)
from .wiring import is_fully_wired

__all__ = [
    "CANONICAL_CMFB_VARIANT",
    "has_cm_control",
    "is_cmfb_compatible",
    "orient_cmfb",
    "prune_cmfb",
    "is_compensation_compatible",
    "stage_inversions",
    "is_load_branch_compatible",
    "untapped_branch_is_dc_defined",
    "is_output_type_compatible",
    "is_pass_gate_buffer_compatible",
    "is_combination_valid",
    "is_pump_branch_valid",
    "is_half_symmetric",
    "is_ring_uniform",
    "is_source_gate_reachable",
    "prune_vctrl_bias",
    "is_stage_interface_compatible",
    "required_pair_type",
    "signal_device_type",
    "CANONICAL_TAIL_CURRENT_VARIANT",
    "is_tail_current_compatible",
    "prune_tail_current",
    "is_fully_wired",
]
