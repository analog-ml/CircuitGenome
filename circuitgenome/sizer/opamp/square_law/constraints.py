"""
OR-Tools CP-SAT model builder for transistor sizing.

Translates performance requirements into integer linear constraints over
discrete W and L variables (in integer multiples of the grid step).

Key linearisation: the gm lower-bound constraint

    gm ≥ gm_req
    ↔  √(2·µCox·(W/L)·IDS) ≥ gm_req
    ↔  2·µCox·IDS·W  ≥  gm_req²·L          [linear in W, L]

and the VDS_sat upper-bound constraint

    √(2·IDS·L/(µCox·W)) ≤ VDS_sat_max
    ↔  2·IDS·L  ≤  µCox·VDS_sat_max²·W     [linear in W, L]

are both linear once W and L are separate integer variables.  The integer
variables count grid steps (W_µm = W·width.step), so each side's step size
is folded into its coefficient.  All floating-point coefficients are scaled
by _SCALE = 10¹² before rounding to integers so that µA/V² and µA
magnitudes map to small integer values.
"""
from __future__ import annotations

from fractions import Fraction

from ortools.sat.python import cp_model

from ...models import MosfetParams, TechParams
from ..physics.plan.matching import matched_groups, mirror_ratios

# Scale factor: converts A²/V² coefficient products to tidy integers.
# With µCox ≈ 90e-6 A/V², IDS ≈ 5e-6 A:
#   2·µCox·IDS·_SCALE = 2·90e-6·5e-6·1e12 = 900  (small integer ✓)
_SCALE = 10**12


def _coeff(value: float) -> int:
    """Round a physical coefficient to its integer CP-SAT representation.

    :param value: the coefficient as a float, e.g. ``2·µCox·IDS·w_step``.
    :returns: ``value`` scaled by ``_SCALE`` and rounded to an integer.
    """
    return round(value * _SCALE)


def build_model(
    transistors: dict[str, tuple],         # ref → (Device, slot_name)
    slot_transistors: dict[str, list],     # slot_name → [Device, ...]
    ids_map: dict[str, float],             # ref → IDS in A
    gm_req_map: dict[str, float],          # ref → required gm in A/V (0 = unconstrained)
    vod_max_map: dict[str, float],         # ref → max VDS_sat in V (inf = unconstrained)
    tech: TechParams,
) -> tuple[cp_model.CpModel, dict[str, cp_model.IntVar], dict[str, cp_model.IntVar]]:
    """Build the CP-SAT sizing model.

    :param transistors: Deduplicated map of all transistors to size,
        keyed by device reference.
    :param slot_transistors: Per-slot transistor lists (for symmetry grouping).
    :param ids_map: Quiescent drain-source current in A for each transistor.
    :param gm_req_map: Required transconductance lower bound in A/V.
        Entries with value ≤ 0 are skipped.
    :param vod_max_map: Maximum VDS_sat (overdrive) in V.
        Entries with value ≥ a large number are skipped.
    :param tech: Technology parameters supplying µCox and the W/L grids.
    :returns: ``(model, W_vars, L_vars)`` where ``W_vars`` and ``L_vars``
        are dicts mapping device reference to the corresponding
        :class:`cp_model.IntVar` (in integer grid steps, not µm).
    """
    model = cp_model.CpModel()

    w_step = tech.width.step
    l_step = tech.length.step
    w_min_int = round(tech.width.min / w_step)
    w_max_int = round(tech.width.max / w_step)
    l_min_int = round(tech.length.min / l_step)
    l_max_int = round(tech.length.max / l_step)

    # --- Decision variables ---
    W: dict[str, cp_model.IntVar] = {}
    L: dict[str, cp_model.IntVar] = {}
    for ref in transistors:
        W[ref] = model.new_int_var(w_min_int, w_max_int, f"W_{ref}")
        L[ref] = model.new_int_var(l_min_int, l_max_int, f"L_{ref}")

    # --- gm lower-bound constraints: 2·µCox·IDS·W ≥ gm_req²·L ---
    # W/L in µm = (W_int·w_step)/(L_int·l_step), so each side carries its step.
    for ref, (device, _slot) in transistors.items():
        gm_req = gm_req_map.get(ref, 0.0)
        if gm_req <= 0.0:
            continue
        ids_a = ids_map.get(ref, 0.0)
        if ids_a == 0.0:
            continue
        params: MosfetParams = tech.nmos if device.type == "nmos" else tech.pmos
        lhs = _coeff(2.0 * params.mu_cox * abs(ids_a) * w_step)  # coefficient of W
        rhs = _coeff(gm_req ** 2 * l_step)                        # coefficient of L
        if lhs > 0 and rhs > 0:
            model.add(lhs * W[ref] >= rhs * L[ref])

    # --- VDS_sat upper-bound constraints: 2·IDS·L ≤ µCox·VDS_sat_max²·W ---
    for ref, (device, _slot) in transistors.items():
        vod_max = vod_max_map.get(ref, float("inf"))
        if vod_max == float("inf") or vod_max <= 0.0:
            continue
        ids_a = ids_map.get(ref, 0.0)
        if ids_a == 0.0:
            continue
        params = tech.nmos if device.type == "nmos" else tech.pmos
        lhs = _coeff(2.0 * abs(ids_a) * l_step)                  # coefficient of L
        rhs = _coeff(params.mu_cox * vod_max ** 2 * w_step)       # coefficient of W
        if lhs > 0 and rhs > 0:
            model.add(lhs * L[ref] <= rhs * W[ref])

    # --- Symmetry constraints: matched devices share one W and one L ---
    # (matched_groups: within the matched slots by type and planned current,
    # and across the halves of a fully-differential gain stage.)
    for group in matched_groups(slot_transistors, ids_map):
        anchor = group[0].ref
        for d in group[1:]:
            model.add(W[d.ref] == W[anchor])
            model.add(L[d.ref] == L[anchor])

    # --- Current-mirror ratio constraints (bias-current consistency) ---
    # Without these, an output's W/L is set only by its own gm/VDS_sat target,
    # so the mirror sources an arbitrary current
    # (I_out = I_ref · (W/L)_out/(W/L)_ref).  Pinning the ratio makes the bias
    # network actually produce the assumed currents.
    mosfets = [device for device, _slot in transistors.values()]
    for reference, output, ratio in mirror_ratios(mosfets, ids_map):
        # I_out / I_ref = (W/L)_out / (W/L)_ref; matched length, scaled width.
        frac = Fraction(ratio).limit_denominator(100)
        model.add(L[output.ref] == L[reference.ref])
        model.add(frac.denominator * W[output.ref] == frac.numerator * W[reference.ref])

    # --- Objective: minimise total gate width (proxy for power and area) ---
    model.minimize(sum(W.values()))

    # --- Branching heuristic: bias_gen transistors first, then others ---
    bias_refs = [
        ref for ref, (_d, slot) in transistors.items() if slot == "bias_gen"
    ]
    other_refs = [ref for ref in transistors if ref not in bias_refs]

    priority_vars = [v for ref in bias_refs for v in (W[ref], L[ref])]
    rest_vars = [v for ref in other_refs for v in (W[ref], L[ref])]

    if priority_vars:
        model.add_decision_strategy(
            priority_vars,
            cp_model.CHOOSE_FIRST,
            cp_model.SELECT_MIN_VALUE,
        )
    if rest_vars:
        model.add_decision_strategy(
            rest_vars,
            cp_model.CHOOSE_FIRST,
            cp_model.SELECT_MIN_VALUE,
        )

    return model, W, L
