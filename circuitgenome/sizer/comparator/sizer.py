"""Size a clocked comparator: one current, and every device from it.

A StrongARM has one quantity worth solving for: ``I_peak``, the tail current
its devices are sized for.  :func:`size_comparator` sizes every device from
it by fixed rules (:func:`size_at`) and searches for the smallest ``I_peak``
whose sizing meets ``delay_max_s`` and, when the spec has one,
``offset_max_v``.  A larger current decides faster but grows every device,
and with them the capacitance each decision switches, so the smallest current
that is fast enough is also the lowest-energy design.

The sized comparator does not have to carry ``I_peak``: a device the rules
want narrower than the technology's minimum width is built at that width.
So the delay and the offset are read from the sized devices, by following one
decision through the clock's edge (:mod:`.decision`), and the closed-form
models read the current the tail switch really passes there.

The rules, for an NMOS-input StrongARM (a PMOS-input one is the mirror image):

- every device at the technology's minimum length;
- the input pair at gm/Id :data:`PAIR_GM_ID` and the latch at
  :data:`LATCH_GM_ID`, with ``I_peak/2`` each; the pair's ``Vgs`` puts the
  tail node at ``vcm − Vgs``;
- with an offset bound, the input pair no narrower than the width whose
  threshold mismatch fits in its share of the bound
  (:data:`LATCH_OFFSET_SHARE`);
- the tail switch wide enough to pass ``I_peak`` at ``Vgs = vdd`` with the
  tail node's voltage across it (the I–V table);
- a degenerated pair's resistors at ``R = DEGENERATION / gm₁``, with ``gm₁``
  at the current the tail switch passes at the width it is built at;
- the output buffer's on-current enough to swing ``cl`` in
  :data:`BUFFER_SHARE` of the delay and reset bounds;
- the reset switches just wide enough to meet the reset bound
  (:data:`RESET_FRACTION` of the clock's half-period without one).

A double-tail comparator is sized the same way, from the preamp's tail
current, with these rules in place of the pair's, the latch's and the reset
switches':

- the input pair at gm/Id :data:`PREAMP_GM_ID`;
- the latch stage's tail current :data:`LATCH_CURRENT_RATIO` times the
  preamp's, its tail switch wide enough to pass it with
  :data:`LATCH_TAIL_VDS` across it, and its input and cross-coupled devices
  at :data:`LATCH_GM_ID` with half of it each;
- the precharge switches just wide enough to bring the input pair's drains
  back in :data:`PRECHARGE_SHARE` of the reset bound.

:doc:`/theory/comparator_sizing` explains each rule.
"""
from __future__ import annotations

import math

from circuitgenome.synthesizer.models import SynthesizedCircuit

from ..devices.device_model import CURRENT_SOURCE, mosfet_params
from ..devices.gmid_lut import GmIdLut
from ..devices.gmid_model import GmIdModel
from ..devices.iv_table import IvTable
from ..models import SizingResult, TechParams, TransistorSizing, UnsupportedTechError
from ..opamp.gmid.intent import intent_for_tech
from . import double_tail
from .decision import Decision
from .double_tail import DoubleTailState
from .models import COMPARATOR_METRICS, ComparatorSpec
from .timing import (
    SETTLE_TO_10_PERCENT,
    LatchState,
    energy,
    noise_sigma,
    reset_time,
)

#: The input pair's gm/Id in 1/V: moderate inversion, the op-amp's signal
#: value, for gain per unit of current (the integration gain ``A_v``).
PAIR_GM_ID = 14.0
#: The latch's gm/Id in 1/V: the table's strongest inversion.  The latch's
#: capacitance per unit of current sets how fast its outputs fall before
#: regeneration, and at gm/Id 14 it is about seven times larger: on GF180 no
#: tail current then reaches a 1 ns delay (#415 decision 5).
LATCH_GM_ID = 6.0
#: ``gm₁·R`` for a degenerated input pair, the op-amp's degeneration factor.
DEGENERATION = 0.5
#: The share of the delay and reset bounds the output buffer may take.
BUFFER_SHARE = 0.25
#: The reset bound used without ``reset_max_s``, as a fraction of the clock's
#: half-period: the reset always finishes before the next decision.
RESET_FRACTION = 0.1
#: The share of an offset target's variance left to the devices behind the
#: input pair; the input pair is widened until its own mismatch fits in the
#: rest.  Their mismatch counts less at the input than the pair's, so a small
#: share costs them little width.
LATCH_OFFSET_SHARE = 0.25
#: The least voltage the tail switch must have across it, in V: below it the
#: switch would have to be impossibly wide to pass the current.
TAIL_VDS_MIN = 0.1
#: The range the search covers ``I_peak`` over, in A.
I_PEAK_RANGE = (1e-6, 10e-3)
#: The ratio between the currents the search tries on its way up the range.
#: The delay does not fall steadily with the current: it dips where a device
#: leaves its minimum width, and stops falling once the devices load
#: themselves.  A step this small does not skip a dip.
I_PEAK_SCAN_RATIO = math.sqrt(2.0)
#: Rounds of the fixed point between the reset switches' widths and the
#: capacitance they add to the nodes they reset.
_RESET_ROUNDS = 8
#: The share of ``delay_max_s`` the predicted delay is sized to.  The decision
#: model (:mod:`.decision`) leaves out the capacitance between gates and
#: drains, and reads the delay 7–34 % short of ngspice on the comparator
#: benchmark, 14 % at the median; this margin covers a quarter.
DELAY_MARGIN = 0.8
#: The share of ``offset_max_v`` the predicted offset is sized to.  The
#: decision model reads the offset within 0.85–1.08 times ngspice's on the
#: comparator benchmark, and the bench's own figure, the spread of 32
#: mismatch draws, is uncertain by about 13 %.
OFFSET_MARGIN = 0.9

#: A double-tail comparator's input pair's gm/Id in 1/V: the table's
#: strongest inversion.  Its drains swing most of the supply before the latch
#: stage reads them, so the preamp has gain to spare, and what sets how fast
#: they fall is the pair's current per unit of its own drain capacitance.
PREAMP_GM_ID = 6.0
#: A double-tail comparator's latch-stage tail current, as a multiple of the
#: preamp's.
LATCH_CURRENT_RATIO = 1.0
#: The voltage the latch stage's tail switch is sized to pass its current
#: at, in V: about what it has across it while the outputs leave their rail.
LATCH_TAIL_VDS = 0.5
#: The share of the reset bound a double-tail comparator's precharge switches
#: may take to bring the input pair's drains back; the rest is for the latch
#: stage's input devices, which then pull the outputs back.
PRECHARGE_SHARE = 0.5

TAIL = "m1_clocked_tail"
PAIR = ("m1_input_pair", "m2_input_pair")
DEGENERATION_RESISTORS = ("r1_input_pair", "r2_input_pair")
RESET_OUTPUTS = ("m1_reset", "m2_reset")
RESET_INTERNAL = ("m3_reset", "m4_reset")
#: A double-tail comparator's second stage: its slot, tail switch and input
#: devices.
LATCH_STAGE = "latch_stage"
LATCH_STAGE_TAIL = f"mt_{LATCH_STAGE}"
LATCH_STAGE_INPUTS = (f"mi1_{LATCH_STAGE}", f"mi2_{LATCH_STAGE}")


def size_comparator(circuit: SynthesizedCircuit, tech: TechParams,
                    spec: ComparatorSpec) -> SizingResult:
    """Size a StrongARM or double-tail comparator to a spec.

    :param circuit: a comparator, as ``synthesize(circuit_type="comparator")``
        builds it.
    :param tech: the technology; it must have a gm/Id table, an I–V table
        and mismatch coefficients for both device types.
    :param spec: the comparator spec.
    :returns: every device's sizing and the predicted metrics, keyed by
        :data:`~.models.COMPARATOR_METRICS`.  A device's ``ids_a`` is the
        current the rules sized it for, the tail switch's ``I_peak``; a
        device at the minimum width carries more.  ``bias_feasible`` is
        ``False``, with no sizing, when the input pair's ``Vgs`` leaves the
        tail switch under :data:`TAIL_VDS_MIN`.
    :raises UnsupportedTechError: when ``tech`` lacks one of the three.
    :raises ValueError: when no ``I_peak`` in :data:`I_PEAK_RANGE` meets
        ``delay_max_s`` and, with an offset bound, ``offset_max_v``, each
        with its margin (:data:`DELAY_MARGIN`, :data:`OFFSET_MARGIN`); or
        the buffer alone takes the whole reset bound.
    """
    if not (getattr(tech, "gmid_lut", None) and getattr(tech, "iv_table", None)
            and tech.nmos.mismatch and tech.pmos.mismatch):
        raise UnsupportedTechError(
            f"Comparator sizing needs a gm/Id table, an I–V table and mismatch "
            f"coefficients; technology '{tech.name}' lacks one.")
    sizer = _sizer_for(circuit, tech, spec)
    headroom = sizer.tail_vds()
    if headroom < TAIL_VDS_MIN:
        return SizingResult(
            transistors={}, resistors={}, capacitors={}, metrics={}, margins={},
            solver_status="GMID", bias_feasible=False,
            warnings=[f"the input pair's Vgs at gm/Id {sizer.pair_gm_id:g} leaves "
                      f"{headroom * 1e3:.0f} mV across the tail switch at "
                      f"vcm = {spec.vcm} V, under the {TAIL_VDS_MIN * 1e3:.0f} mV it needs"])
    return sizer.result(_smallest_current(sizer, spec))


def _smallest_current(sizer: "_Sizer", spec: ComparatorSpec) -> float:
    """The smallest ``I_peak`` whose sizing is predicted to meet
    ``delay_max_s``, with :data:`DELAY_MARGIN` to spare, and, when the spec
    bounds the offset, ``offset_max_v`` with :data:`OFFSET_MARGIN` to spare.

    The search walks up :data:`I_PEAK_RANGE` in steps of
    :data:`I_PEAK_SCAN_RATIO` until a current's sizing meets both, then
    bisects between that current and the one before it.

    :param sizer: the comparator's rules.
    :param spec: the comparator spec.
    :returns: the current in A: the bottom of the range when that already
        meets both.
    :raises ValueError: when no current the search tries meets both.
    """
    low, high = I_PEAK_RANGE
    steps = round(math.log(high / low) / math.log(I_PEAK_SCAN_RATIO))
    below, fastest = None, math.inf
    for k in range(steps + 1):
        meets = low * (high / low) ** (k / steps)
        if sizer.meets_bounds(meets):
            break
        below, fastest = meets, min(fastest, sizer.delay(meets))
    else:
        target = DELAY_MARGIN * spec.delay_max_s
        if fastest > target:
            raise ValueError(
                f"No tail current up to {high * 1e3:g} mA meets the "
                f"{spec.delay_max_s * 1e12:.0f} ps delay with its margin: the fastest is "
                f"{fastest * 1e12:.0f} ps, against {target * 1e12:.0f} ps.")
        raise ValueError(
            f"No tail current up to {high * 1e3:g} mA meets both the "
            f"{spec.delay_max_s * 1e12:.0f} ps delay and the "
            f"{spec.offset_max_v * 1e3:g} mV offset, each with its margin.")
    if below is None:
        return meets
    while meets / below > 1.001:
        mid = math.sqrt(below * meets)
        below, meets = (below, mid) if sizer.meets_bounds(mid) else (mid, meets)
    return meets


def size_at(circuit: SynthesizedCircuit, tech: TechParams, spec: ComparatorSpec,
            i_peak: float) -> tuple[dict[str, TransistorSizing], dict[str, float],
                                    LatchState | DoubleTailState]:
    """Size every device of a comparator for one tail current.

    :param circuit: the comparator.
    :param tech: the technology.
    :param spec: the comparator spec.
    :param i_peak: the tail current the devices are sized for, in A; a
        double-tail comparator's preamp tail current.
    :returns: ``(transistors, resistors, state)``: each device's sizing, the
        degeneration resistors' values and what the models read of the sized
        comparator.  With an offset bound the input pair is no narrower than
        its share of the bound.
    :raises ValueError: when the buffer alone takes the whole reset bound.
    """
    return _sizer_for(circuit, tech, spec).size(i_peak)


def _sizer_for(circuit: SynthesizedCircuit, tech: TechParams,
               spec: ComparatorSpec) -> "_Sizer":
    """The rules for a comparator's kind.

    :param circuit: the comparator.
    :param tech: the technology.
    :param spec: the comparator spec.
    :returns: the double-tail rules for a circuit with a latch stage, the
        StrongARM's otherwise.
    """
    kind = _DoubleTailSizer if LATCH_STAGE in circuit.variant_map else _Sizer
    return kind(circuit, tech, spec)


class _Sizer:
    """The fixed rules for one StrongARM, technology and spec."""

    #: The input pair's gm/Id in 1/V.
    pair_gm_id = PAIR_GM_ID

    def __init__(self, circuit: SynthesizedCircuit, tech: TechParams, spec: ComparatorSpec):
        """Read the circuit's structure and load the two tables.

        :param circuit: the comparator.
        :param tech: the technology.
        :param spec: the comparator spec.
        """
        self.circuit, self.tech, self.spec = circuit, tech, spec
        #: The sizings and the decisions already worked out, by ``I_peak``
        #: and by the sized devices: following a decision is the slow part.
        self._sized: dict[float, tuple] = {}
        self._decisions: dict[tuple, Decision] = {}
        self.model = GmIdModel(tech, GmIdLut(tech.gmid_lut),
                               intent_for_tech(tech.name).role_policy())
        self.iv = IvTable(tech.iv_table)
        self.l_um = tech.length.snap(tech.length.min)
        refs = {ref for ref, _ in circuit.devices}
        nmos_input = circuit.variant_map["input_pair"].polarity == "nmos_input"
        self.pair_type, self.top_type = ("nmos", "pmos") if nmos_input else ("pmos", "nmos")
        stack, top = ("mn", "mp") if nmos_input else ("mp", "mn")
        self.stack = (f"{stack}1_latch", f"{stack}2_latch")
        self.top = (f"{top}1_latch", f"{top}2_latch")
        self.degenerated = DEGENERATION_RESISTORS[0] in refs
        self.resets_internal = RESET_INTERNAL[0] in refs
        self.buffer = sorted(r for r in refs if r.endswith("_output_buffer"))
        self.vth_stack = self.iv.vth(self.pair_type, self.l_um)
        self.vth_top = self.iv.vth(self.top_type, self.l_um)
        self.mismatch = {"nmos": tech.nmos.mismatch, "pmos": tech.pmos.mismatch}
        self.reset_target = (spec.reset_max_s if spec.reset_max_s is not None
                             else RESET_FRACTION * spec.half_period)
        #: The offset the comparator is sized to, in V: the bound with
        #: :data:`OFFSET_MARGIN` to spare, or ``None`` without a bound.
        self.offset_target = (OFFSET_MARGIN * spec.offset_max_v
                              if spec.offset_max_v is not None else None)
        #: The least width in µm an offset bound allows the input devices:
        #: the width at which their mismatch alone takes
        #: ``1 − LATCH_OFFSET_SHARE`` of the target's variance.
        self.pair_w_min_um = 0.0
        if self.offset_target is not None:
            self.pair_w_min_um = self.mismatch[self.pair_type].width_for_sigma(
                self.offset_target * math.sqrt(1.0 - LATCH_OFFSET_SHARE), self.l_um)

    def _device(self, ref: str, dtype: str, ids: float, gm_id: float,
                w_min_um: float = 0.0) -> TransistorSizing:
        """A device of the input pair or the latch, at ``gm_id`` with ``ids``.

        :param ref: the device's reference name.
        :param dtype: ``"nmos"`` or ``"pmos"``.
        :param ids: the drain current it is sized for, in A.
        :param gm_id: the gm/Id it is sized at, in 1/V.
        :param w_min_um: the least width it may have, in µm; a device this
            widens carries ``ids`` at a higher gm/Id than ``gm_id``.
        :returns: its sizing: the width on the grid, the minimum length, and
            the ``Vgs`` it has with ``ids``.
        """
        geom = self.model.geometry_for(dtype, ids, CURRENT_SOURCE, gm_id=gm_id,
                                       l_um=self.l_um)
        w_um = max(geom.w_um, w_min_um)
        return self._switch(ref, dtype, w_um, ids,
                            self.model.vgs(dtype, max(w_um, self.tech.width.min),
                                           self.l_um, ids))

    def _switch(self, ref: str, dtype: str, w_um: float, ids: float,
                vgs: float | None = None) -> TransistorSizing:
        """A device at a width, rounded up to the grid (so a switch sized for a
        bound still meets it) and split into fingers.

        :param ref: the device's reference name.
        :param dtype: ``"nmos"`` or ``"pmos"``.
        :param w_um: the width wanted, in µm, before the grid.
        :param ids: the current recorded for it, in A.
        :param vgs: its gate-source voltage; a switch's is the full supply.
        :returns: its sizing, at the minimum length.
        """
        width = self.tech.width
        w_um = width.snap_total(math.ceil(w_um / width.step - 1e-9) * width.step)
        if vgs is None:
            vgs = self.spec.vdd if dtype == "nmos" else -self.spec.vdd
        return TransistorSizing(ref=ref, w_um=w_um, l_um=self.l_um, ids_a=ids, vgs_v=vgs,
                                vds_sat_v=0.0, fingers=math.ceil(w_um / width.max - 1e-9))

    def _degeneration(self, pair: TransistorSizing, tail: TransistorSizing) -> float:
        """The degeneration resistor: ``R = DEGENERATION / gm₁``.

        ``gm₁`` is the input device's at the current the tail switch passes
        as built, with the rule's voltage across it.  A switch at the
        minimum width passes more than ``I_peak``, and a resistor sized from
        ``I_peak`` would then degenerate the pair far more than the rule
        means.

        :param pair: an input device's sizing.
        :param tail: the tail switch's sizing.
        :returns: the resistor in Ω, or 0 for a plain pair.
        """
        if not self.degenerated:
            return 0.0
        built = tail.w_um * self.iv.id_per_w(self.pair_type, self.l_um, self.spec.vdd,
                                              self.tail_vds())
        return DEGENERATION / self.model.gm(self.pair_type, pair.w_um, self.l_um, built / 2.0)

    def _input_to_rail(self) -> float:
        """The input common mode's distance from the tail's rail, in V.

        :returns: ``vcm`` for an NMOS input pair, ``vdd − vcm`` for a PMOS
            one, in V.
        """
        return self.spec.vcm if self.pair_type == "nmos" else self.spec.vdd - self.spec.vcm

    def tail_vds(self) -> float:
        """The voltage the tail switch is sized to have across it, in V: the
        input's distance from the tail's rail, less the pair's ``Vgs`` and
        the degeneration's drop, ``DEGENERATION`` over the pair's gm/Id.  The
        ``Vgs`` is the pair's at its rule's gm/Id; a pair widened for the
        offset has a smaller one, so the switch has no less than this across
        it.

        :returns: the voltage across the tail switch in V; it is under
            :data:`TAIL_VDS_MIN`, or negative, when the common mode leaves
            the stack too little room.
        """
        gm_id = self.pair_gm_id
        drop = DEGENERATION / gm_id if self.degenerated else 0.0
        return self._input_to_rail() - self.model.lut.vgs(self.pair_type, gm_id, self.l_um) - drop

    def _buffer_current(self) -> float:
        """The output buffer's on-current in A: enough to swing ``cl`` through
        half the supply in its share of the delay, and 90 % of it in its share
        of the reset.

        :returns: the on-current in A, the larger of the two needs.
        """
        spec = self.spec
        return spec.cl * spec.vdd * max(0.5 / (BUFFER_SHARE * spec.delay_max_s),
                                        0.9 / (BUFFER_SHARE * self.reset_target))

    def _size_buffer(self, t: dict[str, TransistorSizing]) -> tuple[float | None, float]:
        """Size the output buffer's inverters, when there is a buffer.

        :param t: the sizings so far; the buffer's devices are added to it.
        :returns: ``(on-current, load)``: the buffer's on-current in A, or
            ``None`` without a buffer, and the capacitance each latch output
            drives in F: the buffer's gates, or ``cl`` without one.
        """
        if not self.buffer:
            return None, self.spec.cl
        spec, l_um = self.spec, self.l_um
        i_on = self._buffer_current()
        for ref in self.buffer:
            dtype = "pmos" if ref.startswith("mp") else "nmos"
            t[ref] = self._switch(
                ref, dtype, i_on / self.iv.id_per_w(dtype, l_um, spec.vdd, spec.vdd / 2), i_on)
        return i_on, sum(self.model.cgs(dtype, t[f"{p}1_output_buffer"].w_um, l_um)
                         for p, dtype in (("mp", "pmos"), ("mn", "nmos")))

    def size(self, i_peak: float):
        """Every device's sizing at ``i_peak``, by the fixed rules: see
        :func:`size_at`.

        :param i_peak: the tail current the devices are sized for, in A.
        :returns: ``(transistors, resistors, state)``, as :func:`size_at`
            returns them; the same objects for the same ``i_peak``.
        """
        if i_peak not in self._sized:
            self._sized[i_peak] = self._size(i_peak)
        return self._sized[i_peak]

    def _size(self, i_peak: float):
        """Every device's sizing at ``i_peak``: see :func:`size_at`.

        :param i_peak: the tail current the devices are sized for, in A.
        :returns: ``(transistors, resistors, state)``: each device's sizing,
            the degeneration resistors' values in Ω and the
            :class:`~.timing.LatchState` the models read.
        """
        spec, model, iv, l_um = self.spec, self.model, self.iv, self.l_um
        half = i_peak / 2.0
        t = {ref: self._device(ref, self.pair_type, half, self.pair_gm_id, self.pair_w_min_um)
             for ref in PAIR}
        t.update({ref: self._device(ref, self.pair_type, half, LATCH_GM_ID)
                  for ref in self.stack})
        t.update({ref: self._device(ref, self.top_type, half, LATCH_GM_ID)
                  for ref in self.top})
        t[TAIL] = self._switch(TAIL, self.pair_type,
                               i_peak / iv.id_per_w(self.pair_type, l_um, spec.vdd,
                                                    self.tail_vds()), i_peak)
        r_degen = self._degeneration(t[PAIR[0]], t[TAIL])
        resistors = {ref: r_degen for ref in DEGENERATION_RESISTORS} if self.degenerated else {}

        i_on, load = self._size_buffer(t)

        pair, stack, top = t[PAIR[0]], t[self.stack[0]], t[self.top[0]]
        c_p_fixed = (model.cdb(self.pair_type, pair.w_um) + model.cdb(self.pair_type, stack.w_um)
                     + model.cgs(self.pair_type, stack.w_um, l_um))
        c_x_fixed = (model.cdb(self.pair_type, stack.w_um) + model.cdb(self.top_type, top.w_um)
                     + model.cgg(self.pair_type, stack.w_um, l_um, half)
                     + model.cgg(self.top_type, top.w_um, l_um, half) + load)
        r_w = iv.r_on_w(self.top_type, l_um, spec.vdd)
        if i_on is not None:
            budget = self.reset_target - spec.cl * 0.9 * spec.vdd / i_on
            if budget <= 0:
                raise ValueError("the output buffer alone takes the whole reset bound")
            x_time = budget / math.log(2.0)
        else:
            x_time = self.reset_target / SETTLE_TO_10_PERCENT
        p_time = self.reset_target / SETTLE_TO_10_PERCENT
        w_x = w_p = self.tech.width.min
        for _ in range(_RESET_ROUNDS):
            c_x = c_x_fixed + model.cdb(self.top_type, w_x)
            c_p = c_p_fixed + (model.cdb(self.top_type, w_p) if self.resets_internal else 0.0)
            w_x, w_p = r_w * c_x / x_time, r_w * c_p / p_time
        for ref in RESET_OUTPUTS:
            t[ref] = self._switch(ref, self.top_type, w_x, 0.0)
        if self.resets_internal:
            for ref in RESET_INTERNAL:
                t[ref] = self._switch(ref, self.top_type, w_p, 0.0)

        decision = self._decision(t, resistors)
        i_tail = decision.peak_current(TAIL)
        gm_pair = model.gm(self.pair_type, pair.w_um, l_um, i_tail / 2.0)
        gm_pair /= 1.0 + gm_pair * r_degen
        state = LatchState(
            i_peak=i_tail,
            c_p=c_p_fixed + (model.cdb(self.top_type, t[RESET_INTERNAL[0]].w_um)
                             if self.resets_internal else 0.0),
            c_x=c_x_fixed + model.cdb(self.top_type, t[RESET_OUTPUTS[0]].w_um),
            gm_pair=gm_pair,
            vth_stack=self.vth_stack, vth_top=self.vth_top,
            resets_internal=self.resets_internal,
            r_reset_x=r_w / t[RESET_OUTPUTS[0]].w_um,
            r_reset_p=(r_w / t[RESET_INTERNAL[0]].w_um if self.resets_internal else None),
            buffer_on_current=i_on,
            decision=decision)
        return t, resistors, state

    def _decision(self, transistors: dict[str, TransistorSizing],
                  resistors: dict[str, float]) -> Decision:
        """The sized comparator, ready to be followed through a decision.

        :param transistors: every transistor's sizing.
        :param resistors: the degeneration resistors' values in Ω.
        :returns: its large-signal model; the same one for the same sizes.
        """
        sizes = (tuple((ref, size.w_um) for ref, size in transistors.items()),
                 tuple(resistors.values()))
        if sizes not in self._decisions:
            self._decisions[sizes] = Decision(
                self.circuit, transistors, resistors, self.tech, self.spec, self.iv,
                evaluates_high=self.pair_type == "nmos")
        return self._decisions[sizes]

    def _timing(self, state) -> dict[str, float]:
        """The metrics the models predict from a sizing's state.

        :param state: what :meth:`size` returned for the models.
        :returns: the delay, energy, reset time, offset and noise, by metric
            key.
        """
        return {"delay_s": state.decision.delay(), "energy_j": energy(state, self.spec),
                "reset_s": reset_time(state, self.spec),
                "offset_sigma_v": state.decision.offset_sigma(),
                "noise_sigma_v": noise_sigma(state)}

    def delay(self, i_peak: float) -> float:
        """The predicted delay in s of the comparator sized for ``i_peak``.

        :param i_peak: the tail current the devices are sized for, in A.
        :returns: the decision delay in s.
        """
        return self.size(i_peak)[2].decision.delay()

    def meets_bounds(self, i_peak: float) -> bool:
        """Whether the comparator sized for ``i_peak`` is predicted to meet
        the bounds the search sizes to.

        :param i_peak: the tail current the devices are sized for, in A.
        :returns: ``True`` when its delay is within :data:`DELAY_MARGIN` of
            ``delay_max_s`` and, with an offset bound, its offset within
            :data:`OFFSET_MARGIN` of ``offset_max_v``.
        """
        decision = self.size(i_peak)[2].decision
        if decision.delay() > DELAY_MARGIN * self.spec.delay_max_s:
            return False
        return self.offset_target is None or decision.offset_sigma() <= self.offset_target

    def input_cm_range(self) -> tuple[float, float]:
        """The input common-mode range the headroom stack allows.

        The tail switch needs :data:`TAIL_VDS_MIN` across it.  On its side
        the input may come no closer to the rail than that plus the pair's
        ``Vgs`` and the degeneration's drop; on the other side nothing stacks
        between the input and the rail.

        :returns: ``(lowest, highest)`` common mode in V.
        """
        slack = self.tail_vds() - TAIL_VDS_MIN
        if self.pair_type == "nmos":
            return self.spec.vcm - slack, self.spec.vdd
        return self.spec.vss, self.spec.vcm + slack

    def kickback_charge(self, pair: TransistorSizing) -> float:
        """The charge an input device's gate takes from its source over one
        decision: ``W·L·Cox`` times the input's distance from the tail's rail.

        A decision ends with the device's drain and source both at the tail's
        rail, so its whole channel is formed and its gate oxide holds the
        input's distance from that rail.  After a reset the device is off and
        its gate holds almost none.

        :param pair: an input device's sizing.
        :returns: the charge in C.
        """
        cox = mosfet_params(self.tech, self.pair_type).cox
        return pair.w_um * pair.l_um * cox * self._input_to_rail()

    def result(self, i_peak: float) -> SizingResult:
        """The sizing at ``i_peak``, with its predicted metrics and margins.

        :param i_peak: the tail current the devices are sized for, in A.
        :returns: every device's sizing, the degeneration resistors' values,
            the predicted metrics and a margin for each bound the spec sets.
        """
        transistors, resistors, state = self.size(i_peak)
        cm_low, cm_high = self.input_cm_range()
        metrics = {**self._timing(state),
                   "input_cm_min_v": cm_low, "input_cm_max_v": cm_high,
                   "kickback_c": self.kickback_charge(transistors[PAIR[0]])}
        margins = {m.key: m.margin(metrics[m.key], self.spec) for m in COMPARATOR_METRICS
                   if getattr(self.spec, m.spec_field) is not None}
        return SizingResult(transistors=transistors, resistors=resistors, capacitors={},
                            metrics=metrics, margins=margins, solver_status="GMID")


class _DoubleTailSizer(_Sizer):
    """The fixed rules for one double-tail comparator, technology and spec."""

    pair_gm_id = PREAMP_GM_ID

    def __init__(self, circuit: SynthesizedCircuit, tech: TechParams, spec: ComparatorSpec):
        """Read the circuit's structure and load the two tables.

        :param circuit: the comparator.
        :param tech: the technology.
        :param spec: the comparator spec.
        """
        super().__init__(circuit, tech, spec)
        # The cross-coupled devices: on the side the outputs reset to (the
        # input pair's type), and on the latch stage's tail.
        rail, tail = ("mn", "mp") if self.pair_type == "nmos" else ("mp", "mn")
        self.cross_rail = (f"{rail}1_{LATCH_STAGE}", f"{rail}2_{LATCH_STAGE}")
        self.cross_tail = (f"{tail}1_{LATCH_STAGE}", f"{tail}2_{LATCH_STAGE}")

    def _size(self, i_peak: float):
        """Every device's sizing at ``i_peak``: see :func:`size_at`.

        :param i_peak: the preamp's tail current the devices are sized for,
            in A.
        :returns: ``(transistors, resistors, state)``: each device's sizing,
            the degeneration resistors' values in Ω and the
            :class:`~.double_tail.DoubleTailState` the models read.
        """
        spec, model, iv, l_um = self.spec, self.model, self.iv, self.l_um
        pair_type, other_type = self.pair_type, self.top_type
        i_latch = LATCH_CURRENT_RATIO * i_peak
        half, half_latch = i_peak / 2.0, i_latch / 2.0
        t = {ref: self._device(ref, pair_type, half, self.pair_gm_id, self.pair_w_min_um)
             for ref in PAIR}
        t.update({ref: self._device(ref, pair_type, half_latch, LATCH_GM_ID)
                  for ref in (*LATCH_STAGE_INPUTS, *self.cross_rail)})
        t.update({ref: self._device(ref, other_type, half_latch, LATCH_GM_ID)
                  for ref in self.cross_tail})
        t[TAIL] = self._switch(TAIL, pair_type,
                               i_peak / iv.id_per_w(pair_type, l_um, spec.vdd,
                                                    self.tail_vds()), i_peak)
        t[LATCH_STAGE_TAIL] = self._switch(
            LATCH_STAGE_TAIL, other_type,
            i_latch / iv.id_per_w(other_type, l_um, spec.vdd, LATCH_TAIL_VDS), i_latch)
        r_degen = self._degeneration(t[PAIR[0]], t[TAIL])
        resistors = {ref: r_degen for ref in DEGENERATION_RESISTORS} if self.degenerated else {}
        i_on, load = self._size_buffer(t)

        pair, stage_input = t[PAIR[0]], t[LATCH_STAGE_INPUTS[0]]
        rail, tail = t[self.cross_rail[0]], t[self.cross_tail[0]]
        c_p_fixed = (model.cdb(pair_type, pair.w_um)
                     + model.cgg(pair_type, stage_input.w_um, l_um, half_latch))
        c_x = (model.cdb(pair_type, stage_input.w_um) + model.cdb(pair_type, rail.w_um)
               + model.cdb(other_type, tail.w_um)
               + model.cgg(pair_type, rail.w_um, l_um, half_latch)
               + model.cgg(other_type, tail.w_um, l_um, half_latch) + load)
        r_w = iv.r_on_w(other_type, l_um, spec.vdd)
        p_time = PRECHARGE_SHARE * self.reset_target / SETTLE_TO_10_PERCENT
        w_p = self.tech.width.min
        for _ in range(_RESET_ROUNDS):
            w_p = r_w * (c_p_fixed + model.cdb(other_type, w_p)) / p_time
        for ref in RESET_OUTPUTS:
            t[ref] = self._switch(ref, other_type, w_p, 0.0)
        precharge = t[RESET_OUTPUTS[0]]

        decision = self._decision(t, resistors)
        i_preamp = decision.peak_current(TAIL)
        i_stage = decision.peak_current(LATCH_STAGE_TAIL)
        gm_pair = model.gm(pair_type, pair.w_um, l_um, i_preamp / 2.0)
        gm_pair /= 1.0 + gm_pair * r_degen
        state = DoubleTailState(
            i_preamp=i_preamp, i_latch=i_stage,
            c_p=c_p_fixed + model.cdb(other_type, precharge.w_um), c_x=c_x,
            gm_pair=gm_pair,
            gm_input=model.gm(pair_type, stage_input.w_um, l_um, i_stage / 2.0),
            gm_source=model.gm(other_type, tail.w_um, l_um, i_stage / 2.0),
            v_let=abs(model.vgs(pair_type, stage_input.w_um, l_um, i_stage / 2.0)),
            vth_latch=self.vth_stack,
            r_precharge=r_w / precharge.w_um,
            r_input=iv.r_on_w(pair_type, l_um, spec.vdd) / stage_input.w_um,
            buffer_on_current=i_on,
            decision=decision)
        return t, resistors, state

    def _timing(self, state: DoubleTailState) -> dict[str, float]:
        """The metrics the models predict from a sizing's state.

        :param state: what :meth:`size` returned for the models.
        :returns: the delay, energy, reset time, offset and noise, by metric
            key.
        """
        return {"delay_s": state.decision.delay(),
                "energy_j": double_tail.energy(state, self.spec),
                "reset_s": double_tail.reset_time(state, self.spec),
                "offset_sigma_v": state.decision.offset_sigma(),
                "noise_sigma_v": double_tail.noise_sigma(state, self.spec)}
