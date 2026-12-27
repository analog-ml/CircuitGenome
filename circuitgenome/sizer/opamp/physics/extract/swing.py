"""How close to each rail a sized amplifier's output can swing.

Two things limit it.  The output devices need their saturation voltage of
headroom -- and behind a source-follower buffer the output also sits one
``|Vgs|`` away from the node that drives it.  A difference-difference CMFB
stops holding the output common mode once its sense pairs have steered their
whole tail current.  :func:`output_swing_headroom` is the tighter of the two
on each side; :func:`check_follower_swing` and :func:`check_cmfb_sense_swing`
reject a sizing whose swing spec is clearly out of reach.
"""
from __future__ import annotations

import math

from circuitgenome.synthesizer.models import Device

from ...models import SizingSpec
from ....models import TransistorSizing
from ....devices.device_model import DeviceModel
from ....network.stacks import first_by_drain, stack_from
from ..structure.circuit_view import CircuitView
from ..structure.conventions import (
    SECOND_STAGE_ORDER,
    THIRD_STAGE_ORDER,
    first_present_devices,
    is_fully_differential,
    is_signal_device,
)
from ..structure.recognition import gain_stage_output_net, output_follower

#: How far (V) the follower's level-shifted swing edge may miss the spec before
#: :func:`check_follower_swing` rejects the sizing.  The model is conservative
#: there: the swing bench keeps tracking (loop slope ≥ 0.7) a little past the
#: point where the driving device leaves saturation -- measured at up to
#: 0.15 V beyond the modelled edge on gf180 and 0.11 V on ptm45.  Rejecting
#: only clearer misses leaves a near-miss candidate to SPICE, which remains
#: the authority for accepts.
_FOLLOWER_SWING_TOL_V = 0.2


#: How far (V) a DDA CMFB's sense-range swing edge may miss the spec before
#: :func:`check_cmfb_sense_swing` rejects the sizing.  On 24 sampled gf180
#: DDA designs the bench edge landed up to 0.11 V beyond the modelled
#: ``Vocm ± √2·Vdsat`` (and up to 0.13 V short of it): how fast the CM drifts
#: once the pairs saturate depends on the rest of the amplifier.  As with the
#: follower gate, only clearer misses are rejected; SPICE decides the rest.
_CMFB_SENSE_SWING_TOL_V = 0.15


def _fd_symmetric(
    slot_transistors: dict[str, list[Device]],
    hi: float | None,
    lo: float | None,
) -> tuple[float | None, float | None]:
    """``(below_vdd, above_vss)`` with a buffered FD pair's swing symmetry applied.

    The CMFB holds a fully-differential pair's output CM at ``Vocm``, so the
    outputs move as mirror images, ``outn = 2·Vocm − outp``: one output's high
    edge is the other's low edge, and each edge is bounded by
    ``Vocm ± min(Vocm − (Vss + lo), (Vdd − hi) − Vocm)`` (issue #281).  With
    ``Vocm`` at mid-rail, where every testbench rig drives ``vcm_ref``, that is
    the larger headroom on both sides.

    Applied only behind a follower ``output_stage``, whose ``|Vgs|`` shift is
    a hard limit a whole threshold from the rail.  An unbuffered stage's
    ``Vdsat`` limits are soft -- the swing bench keeps tracking almost to the
    rails (gf180: 0.01-0.05 V from each) -- so mirroring the larger of them
    would only make the other edge more pessimistic.  Single-ended and
    unbuffered circuits, and a side left unplaced, come back unchanged.

    :param slot_transistors: FBR slot name -> MOSFETs in that slot.
    :param hi: the output's headroom below ``Vdd`` in V, or ``None`` when it
        could not be placed.
    :param lo: the output's headroom above ``Vss`` in V, or ``None`` when it
        could not be placed.
    :returns: ``(below_vdd, above_vss)`` in V: the larger of the two on both
        sides for a buffered fully-differential circuit, else ``(hi, lo)``
        unchanged.
    """
    if (not is_fully_differential(slot_transistors)
            or output_follower(slot_transistors)[0] is None or hi is None or lo is None):
        return hi, lo
    tight = max(hi, lo)
    return tight, tight


def _vdsat_of(devs: list[Device], sizing, dtype: str) -> float | None:
    """``Vdsat`` in V of the first ``dtype`` device of ``devs`` that is sized.

    :param devs: the devices to look through.
    :param sizing: ref -> the device's solved sizing.
    :param dtype: the device type wanted, ``"nmos"`` or ``"pmos"``.
    :returns: the saturation voltage in V of the first device of that type,
        or ``None`` when there is none or it is unsized.
    """
    d = next((d for d in devs if d.type == dtype), None)
    s = sizing.get(d.ref) if d is not None else None
    return s.vds_sat_v if s is not None else None


def _rail_side_output_devices(stage: list[Device]) -> list[Device]:
    """The devices of a gain stage that hold its output away from each rail.

    From the stage's output (:func:`~.recognition.gain_stage_output_net`)
    each type's stack is followed down to the device on the rail; under a
    cascode it is that device, not the cascode, that is read (issue #544).

    :param stage: the MOSFETs of the gain stage's slot.
    :returns: the rail-side NMOS and PMOS of the stage's output branch;
        ``[]`` when the stage has no output net.
    """
    output = gain_stage_output_net(stage)
    stacks = (list(stack_from(output, first_by_drain(stage, dtype)))
              for dtype in ("nmos", "pmos"))
    return [stack[-1] for stack in stacks if stack]


def _stage_swing_headroom(
    view: CircuitView,
    sizing: dict[str, TransistorSizing],
    model: DeviceModel,
    spec: SizingSpec,
) -> tuple[float | None, float | None]:
    """``(below_vdd, above_vss)`` the output devices alone allow.

    Without an output buffer the output node belongs to the last gain stage
    -- the third on a three-stage amplifier, else the second -- and each
    rail-side device of its output branch (:func:`_rail_side_output_devices`)
    leaves saturation ``Vdsat`` from its rail.

    Behind a source-follower ``output_stage`` the output sits one ``|Vgs|``
    away from the node that drives it, so on one side the follower shifts the
    whole swing away from the rail:

    * PMOS follower (``out = in + |Vgs|``, current source to ``Vdd``): the
      output cannot fall below ``Vss + Vdsat_n(driver) + |Vgs_f|``, and cannot
      rise above ``Vdd − Vdsat(current source)``.
    * NMOS follower (``out = in − Vgs``, current sink to ``Vss``): the output
      cannot rise above ``Vdd − Vdsat_p(driver) − Vgs_f``, and cannot fall
      below ``Vss + Vdsat(current sink)``.

    The driver is whatever device pulls the follower's gate net toward that
    rail -- the last gain stage.  ``Vgs_f`` is the sized follower's own
    (LUT or square-law, ``Vsb = 0``) value plus the body-effect rise when its
    bulk is not tied to its source: at the level-shifted edge the source sits
    ``(Vdd − Vss) − headroom`` from the bulk rail, so the headroom is solved as
    a fixed point (the shift shrinks as the headroom grows, so it converges in
    a few steps).  An entry is ``None`` when the device it needs is unsized.

    :param view: the circuit, by slot.
    :param sizing: ref -> the device's solved sizing.
    :param model: the device model, read for the follower's body effect.
    :param spec: the spec, read for the rail voltages.
    :returns: ``(below_vdd, above_vss)``: the output's headroom to each rail
        in V.
    """
    fol, bias_devs = output_follower(view.slot_transistors)
    if fol is None:
        last_stage = (first_present_devices(view.slot_transistors, THIRD_STAGE_ORDER)
                      or first_present_devices(view.slot_transistors, SECOND_STAGE_ORDER))
        on_output = _rail_side_output_devices(last_stage)
        return (_vdsat_of(on_output, sizing, "pmos"),
                _vdsat_of(on_output, sizing, "nmos"))

    s_fol = sizing.get(fol.ref)
    own = _vdsat_of(bias_devs, sizing, fol.type)
    gate = fol.terminals.get("g")
    drivers = [d for d in view.mosfets if d.terminals.get("d") == gate]
    drv = _vdsat_of(drivers, sizing,
                    "nmos" if fol.type == "pmos" else "pmos")
    shifted = None
    if s_fol is not None and drv is not None:
        base = drv + abs(s_fol.vgs_v)
        body_tied = fol.terminals.get("b") == fol.terminals.get("s")
        shifted = base
        for _ in range(20):
            vsb = 0.0 if body_tied else (spec.vdd - spec.vss) - shifted
            shifted = base + model.body_vth_shift(fol.type, vsb)
    return (own, shifted) if fol.type == "pmos" else (shifted, own)


def cmfb_sense_range(
    view: CircuitView, sizing: dict[str, TransistorSizing],
) -> float | None:
    """How far (V) each output can move from the output CM before a DDA CMFB
    loses it, or ``None`` when the CMFB does not sense the outputs directly.

    A difference-difference CMFB senses each output with its own differential
    pair against ``vcm_ref`` (issue #272).  As the outputs split, each pair
    steers its tail toward one side; once a pair has steered the whole tail,
    its summed branch currents stop responding to the common mode, so the CM
    loop has no gain left and the output CM wanders off.  A square-law pair
    has steered its whole tail at a differential input of
    ``√2 · Vov``, so each output stays CM-regulated within
    ``Vocm ± √2 · Vdsat(sense device)``, with ``Vdsat`` taken at the
    quiescent half-tail current.  A resistive-sense CMFB averages the outputs
    through resistors first, so its pair sees only the common mode and sets
    no such limit.

    The sense devices are the CMFB signal devices gated directly by a net that
    a MOSFET outside the CMFB drives, i.e. an amplifier output.  If several
    are sized, the narrowest range wins.

    :param view: the circuit; its ``cmfb`` slot and its MOSFETs are read.
    :param sizing: ref -> the device's solved sizing.
    :returns: the range in V, ``√2 · Vdsat`` of the sense device with the
        smallest ``Vdsat``; ``None`` without a sized sense device.
    """
    cmfb = [d for d in view.slot_transistors.get("cmfb", [])
            if d.type in ("nmos", "pmos")]
    own = {d.ref for d in cmfb}
    driven = {d.terminals.get("d") for d in view.mosfets if d.ref not in own}
    vdsats = [sizing[d.ref].vds_sat_v for d in cmfb
              if is_signal_device(d) and d.terminals.get("g") in driven
              and d.ref in sizing]
    return math.sqrt(2.0) * min(vdsats) if vdsats else None


def output_swing_headroom(
    view: CircuitView,
    sizing: dict[str, TransistorSizing],
    model: DeviceModel,
    spec: SizingSpec,
) -> tuple[float | None, float | None]:
    """``(below_vdd, above_vss)``: how close to each rail the output can swing.

    The tighter of two limits on each side:

    * the output devices (:func:`_stage_swing_headroom`): the last stage's
      rail-side ``Vdsat``, or a source-follower's level shift on top of it;
    * a DDA CMFB's sense range (:func:`cmfb_sense_range`): beyond
      ``Vocm ± range`` the output CM is no longer held.  ``Vocm`` is
      mid-rail, where every testbench rig drives ``vcm_ref``.

    Behind a follower on a fully-differential circuit the outputs swing
    symmetrically about ``Vocm``, so the follower-shifted side bounds both
    edges (:func:`_fd_symmetric`).  An entry is ``None`` when neither limit can be
    placed on that side.

    :param view: the circuit, by slot.
    :param sizing: ref -> the device's solved sizing.
    :param model: the device model, read for a follower's body effect.
    :param spec: the spec, read for the rail voltages.
    :returns: ``(below_vdd, above_vss)``: the output's headroom to each rail
        in V.
    """
    hi, lo = _fd_symmetric(view.slot_transistors,
                           *_stage_swing_headroom(view, sizing, model, spec))
    rng = cmfb_sense_range(view, sizing)
    if rng is None:
        return hi, lo
    cm_head = (spec.vdd - spec.vss) / 2.0 - rng
    return (cm_head if hi is None else max(hi, cm_head),
            cm_head if lo is None else max(lo, cm_head))


def check_follower_swing(
    view: CircuitView,
    sizing: dict[str, TransistorSizing],
    model: DeviceModel,
    spec: SizingSpec,
) -> tuple[list[str], bool]:
    """``(warnings, feasible)`` for a follower output stage's level shift.

    ``feasible`` is ``False`` when the level-shifted swing edge
    (:func:`_stage_swing_headroom`) misses its spec bound by more than
    :data:`_FOLLOWER_SWING_TOL_V`.  On a fully-differential circuit the
    outputs swing symmetrically about mid-rail (:func:`_fd_symmetric`), so the
    shift bounds the mirrored edge as well and both are checked.  No other
    sizing knob can recover it: the shift is the follower's ``|Vgs|``, which
    even weak inversion cannot take below roughly ``Vth``.  Circuits without a
    follower always pass.

    :param view: the circuit, by slot.
    :param sizing: ref -> the device's solved sizing.
    :param model: the device model, read for the follower's body effect.
    :param spec: the spec, read for the rail voltages and the swing bounds.
    :returns: ``(warnings, feasible)``: one message naming the missed swing
        edges when ``feasible`` is ``False``, else an empty list.
    """
    fol, _bias = output_follower(view.slot_transistors)
    if fol is None:
        return [], True
    hi, lo = _stage_swing_headroom(view, sizing, model, spec)
    shifted = lo if fol.type == "pmos" else hi   # PMOS lifts low, NMOS drops high
    if shifted is None:
        return [], True
    sides = ("low",) if fol.type == "pmos" else ("high",)
    if is_fully_differential(view.slot_transistors):
        sides = ("high", "low")
    misses = []
    for side in sides:
        if side == "low":
            bound, reached, sign = spec.output_swing_min_v, spec.vss + shifted, 1.0
        else:
            bound, reached, sign = spec.output_swing_max_v, spec.vdd - shifted, -1.0
        if bound is not None and sign * (reached - bound) > _FOLLOWER_SWING_TOL_V:
            misses.append(f"the {side} swing to {reached:.2f} V against the "
                          f"{bound:.2f} V spec")
    if not misses:
        return [], True
    return [f"{fol.ref}: {fol.type} source-follower output stage cannot meet "
            f"the swing spec — its |Vgs| level shift limits "
            f"{' and '.join(misses)}; relax the swing spec, raise the supply "
            f"or use an unbuffered topology."], False


def check_cmfb_sense_swing(
    view: CircuitView,
    sizing: dict[str, TransistorSizing],
    spec: SizingSpec,
) -> tuple[list[str], bool]:
    """``(warnings, feasible)`` for a DDA CMFB's sense range (issue #272).

    ``feasible`` is ``False`` when either CM-regulated swing edge,
    ``Vocm ± range`` (:func:`cmfb_sense_range`), misses its spec bound by
    more than :data:`_CMFB_SENSE_SWING_TOL_V`.  The range is set by the sense
    pairs' overdrive, which the sizer does not adjust: a larger overdrive
    would widen it, but only up to about ``Vocm − Vth − Vdsat(tail)`` (the
    tail must stay saturated while one device carries it all) and at the
    cost of CM-loop gain.  Circuits without a DDA CMFB always pass.

    :param view: the circuit, by slot.
    :param sizing: ref -> the device's solved sizing.
    :param spec: the spec, read for the rail voltages and the swing bounds.
    :returns: ``(warnings, feasible)``: one message naming the missed swing
        edges when ``feasible`` is ``False``, else an empty list.
    """
    rng = cmfb_sense_range(view, sizing)
    if rng is None:
        return [], True
    vocm = (spec.vdd + spec.vss) / 2.0
    hi, lo = vocm + rng, vocm - rng
    misses = []
    if (spec.output_swing_max_v is not None
            and spec.output_swing_max_v - hi > _CMFB_SENSE_SWING_TOL_V):
        misses.append(f"the high swing to {hi:.2f} V against the "
                      f"{spec.output_swing_max_v:.2f} V spec")
    if (spec.output_swing_min_v is not None
            and lo - spec.output_swing_min_v > _CMFB_SENSE_SWING_TOL_V):
        misses.append(f"the low swing to {lo:.2f} V against the "
                      f"{spec.output_swing_min_v:.2f} V spec")
    if not misses:
        return [], True
    return [f"cmfb: the difference-difference CMFB holds the output common "
            f"mode only within ±{rng:.2f} V of {vocm:.2f} V (beyond it each "
            f"sense pair has steered its whole tail), which limits "
            f"{' and '.join(misses)}; relax the swing spec or use a "
            f"resistive-sense CMFB."], False
