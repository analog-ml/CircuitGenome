"""Size a StrongARM comparator: one current, and every device from it.

A StrongARM has one quantity worth solving for: ``I_peak``, the current the
tail switch passes while the comparator decides.  :func:`size_comparator`
sizes every device from it by fixed rules (:func:`size_at`) and bisects for the
smallest ``I_peak`` whose predicted delay meets ``delay_max_s``.  A larger
current decides faster but grows every device, and with them the capacitance
each decision switches, so the smallest current fast enough is also the
lowest-energy design.

The rules, for an NMOS-input StrongARM (a PMOS-input one is the mirror image):

- every device at the technology's minimum length;
- the input pair at gm/Id :data:`PAIR_GM_ID` and the latch at
  :data:`LATCH_GM_ID`, with ``I_peak/2`` each; the pair's ``Vgs`` puts the
  tail node at ``vcm − Vgs``;
- with an offset bound, the input pair and the latch no narrower than the
  widths whose threshold mismatch fits in their shares of the bound
  (:data:`LATCH_OFFSET_SHARE`);
- a degenerated pair's resistors at ``R = DEGENERATION / gm₁``;
- the tail switch wide enough to pass ``I_peak`` at ``Vgs = vdd`` with the
  tail node's voltage across it (the I–V table);
- the output buffer's on-current enough to swing ``cl`` in
  :data:`BUFFER_SHARE` of the delay and reset bounds;
- the reset switches just wide enough to meet the reset bound
  (:data:`RESET_FRACTION` of the clock's half-period without one).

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
from .models import COMPARATOR_METRICS, ComparatorSpec
from .timing import (
    SETTLE_TO_10_PERCENT,
    LatchState,
    delay,
    energy,
    integration_gain,
    offset_sigma,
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
#: The share of an offset bound's variance the latch's two device pairs may
#: take, half each; the input pair has the rest.  The latch's mismatch counts
#: ``1/A_v`` as much as the pair's, so a small share costs it little width.
LATCH_OFFSET_SHARE = 0.25
#: The least voltage the tail switch must have across it, in V: below it the
#: switch would have to be impossibly wide to pass the current.
TAIL_VDS_MIN = 0.1
#: The range the bisection searches ``I_peak`` over, in A.
I_PEAK_RANGE = (1e-6, 10e-3)
#: Rounds of the fixed point between the reset switches' widths and the
#: capacitance they add to the nodes they reset.
_RESET_ROUNDS = 8

TAIL = "m1_clocked_tail"
PAIR = ("m1_input_pair", "m2_input_pair")
DEGENERATION_RESISTORS = ("r1_input_pair", "r2_input_pair")
RESET_OUTPUTS = ("m1_reset", "m2_reset")
RESET_INTERNAL = ("m3_reset", "m4_reset")


def size_comparator(circuit: SynthesizedCircuit, tech: TechParams,
                    spec: ComparatorSpec) -> SizingResult:
    """Size a StrongARM comparator to a spec.

    :param circuit: a comparator, as ``synthesize(circuit_type="comparator")``
        builds it.
    :param tech: the technology; it must have a gm/Id table, an I–V table
        and mismatch coefficients for both device types.
    :param spec: the comparator spec.
    :returns: every device's sizing and the predicted metrics, keyed by
        :data:`~.models.COMPARATOR_METRICS`; the tail switch's ``ids_a`` is
        ``I_peak``.  ``bias_feasible`` is ``False``, with no sizing, when the
        input pair's ``Vgs`` leaves the tail switch under
        :data:`TAIL_VDS_MIN`.
    :raises UnsupportedTechError: when ``tech`` lacks one of the three.
    :raises ValueError: when no ``I_peak`` in :data:`I_PEAK_RANGE` meets
        ``delay_max_s``, or the buffer alone takes the whole reset bound.
    """
    if not (getattr(tech, "gmid_lut", None) and getattr(tech, "iv_table", None)
            and tech.nmos.mismatch and tech.pmos.mismatch):
        raise UnsupportedTechError(
            f"Comparator sizing needs a gm/Id table, an I–V table and mismatch "
            f"coefficients; technology '{tech.name}' lacks one.")
    sizer = _Sizer(circuit, tech, spec)
    headroom = sizer.tail_vds(I_PEAK_RANGE[0])
    if headroom < TAIL_VDS_MIN:
        return SizingResult(
            transistors={}, resistors={}, capacitors={}, metrics={}, margins={},
            solver_status="GMID", bias_feasible=False,
            warnings=[f"the input pair's Vgs at gm/Id {PAIR_GM_ID:g} leaves "
                      f"{headroom * 1e3:.0f} mV across the tail switch at "
                      f"vcm = {spec.vcm} V, under the {TAIL_VDS_MIN * 1e3:.0f} mV it needs"])
    low, high = I_PEAK_RANGE
    if sizer.delay(high) > spec.delay_max_s:
        raise ValueError(
            f"No tail current up to {high * 1e3:g} mA meets the {spec.delay_max_s * 1e12:.0f} ps "
            f"delay: the fastest is {sizer.delay(high) * 1e12:.0f} ps.")
    if sizer.delay(low) <= spec.delay_max_s:
        return sizer.result(low)
    while high / low > 1.001:
        mid = math.sqrt(low * high)
        low, high = (low, mid) if sizer.delay(mid) <= spec.delay_max_s else (mid, high)
    return sizer.result(high)


def size_at(circuit: SynthesizedCircuit, tech: TechParams, spec: ComparatorSpec,
            i_peak: float) -> tuple[dict[str, TransistorSizing], dict[str, float], LatchState]:
    """Size every device of a StrongARM for one tail current.

    :param circuit: the comparator.
    :param tech: the technology.
    :param spec: the comparator spec.
    :param i_peak: the tail current while deciding, in A.
    :returns: ``(transistors, resistors, state)``: each device's sizing, the
        degeneration resistors' values and what the timing models read.
    :raises ValueError: when the buffer alone takes the whole reset bound.
    """
    return _Sizer(circuit, tech, spec).size(i_peak)


class _Sizer:
    """The fixed rules for one comparator, technology and spec."""

    def __init__(self, circuit: SynthesizedCircuit, tech: TechParams, spec: ComparatorSpec):
        """Read the circuit's structure and load the two tables.

        :param circuit: the comparator.
        :param tech: the technology.
        :param spec: the comparator spec.
        """
        self.tech, self.spec = tech, spec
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

    def _device(self, ref: str, dtype: str, ids: float, gm_id: float,
                w_min_um: float = 0.0) -> TransistorSizing:
        """A device of the input pair or the latch, at ``gm_id`` with ``ids``.

        :param w_min_um: the least width it may have, in µm; a device this
            widens carries ``ids`` at a higher gm/Id than ``gm_id``.
        """
        geom = self.model.geometry_for(dtype, ids, CURRENT_SOURCE, gm_id=gm_id,
                                       l_um=self.l_um)
        w_um = max(geom.w_um, w_min_um)
        return self._switch(ref, dtype, w_um, ids,
                            self.model.vgs(dtype, max(w_um, self.tech.width.min),
                                           self.l_um, ids))

    def _sigma(self, dtype: str, device: TransistorSizing) -> float:
        """The standard deviation of the threshold difference between
        ``device`` and its twin, in V."""
        return self.mismatch[dtype].sigma_delta_vth(device.w_um, device.l_um)

    def _switch(self, ref: str, dtype: str, w_um: float, ids: float,
                vgs: float | None = None) -> TransistorSizing:
        """A device at a width, rounded up to the grid (so a switch sized for a
        bound still meets it) and split into fingers.

        :param vgs: its gate-source voltage; a switch's is the full supply.
        """
        width = self.tech.width
        w_um = width.snap_total(math.ceil(w_um / width.step - 1e-9) * width.step)
        if vgs is None:
            vgs = self.spec.vdd if dtype == "nmos" else -self.spec.vdd
        return TransistorSizing(ref=ref, w_um=w_um, l_um=self.l_um, ids_a=ids, vgs_v=vgs,
                                vds_sat_v=0.0, fingers=math.ceil(w_um / width.max - 1e-9))

    def _degeneration(self, i_peak: float) -> float:
        """The degeneration resistor in Ω, or 0 for a plain pair."""
        if not self.degenerated:
            return 0.0
        return DEGENERATION / (PAIR_GM_ID * i_peak / 2.0)

    def _input_to_rail(self) -> float:
        """The input common mode's distance from the tail's rail, in V."""
        return self.spec.vcm if self.pair_type == "nmos" else self.spec.vdd - self.spec.vcm

    def tail_vds(self, i_peak: float) -> float:
        """The voltage the tail switch has across it, in V: the input's
        distance from the tail's rail, less the pair's ``Vgs`` and the
        degeneration's drop.  The ``Vgs`` is the pair's at :data:`PAIR_GM_ID`;
        a pair widened for the offset has a smaller one, so the switch has no
        less than this across it."""
        vgs = self.model.lut.vgs(self.pair_type, PAIR_GM_ID, self.l_um)
        return self._input_to_rail() - vgs - (i_peak / 2.0) * self._degeneration(i_peak)

    def _buffer_current(self) -> float:
        """The output buffer's on-current in A: enough to swing ``cl`` through
        half the supply in its share of the delay, and 90 % of it in its share
        of the reset."""
        spec = self.spec
        return spec.cl * spec.vdd * max(0.5 / (BUFFER_SHARE * spec.delay_max_s),
                                        0.9 / (BUFFER_SHARE * self.reset_target))

    def size(self, i_peak: float):
        """Every device's sizing at ``i_peak``: see :func:`size_at`.

        With an offset bound the devices are sized twice: once by the rules,
        to read the gain ``A_v`` in front of the latch, then with the input
        pair and the latch no narrower than their shares of the bound allow.
        The input pair's mismatch may be ``√(1 − LATCH_OFFSET_SHARE)`` of the
        bound, and each of the latch's two pairs ``A_v·√(LATCH_OFFSET_SHARE/2)``
        of it.  Widening the input pair only raises ``A_v``, so the second
        sizing's predicted offset is within the bound.
        """
        sizing = self._size(i_peak)
        bound = self.spec.offset_max_v
        if bound is None:
            return sizing
        pair_sigma = bound * math.sqrt(1.0 - LATCH_OFFSET_SHARE)
        latch_sigma = bound * integration_gain(sizing[2]) * math.sqrt(LATCH_OFFSET_SHARE / 2.0)
        pair_rule, top_rule = self.mismatch[self.pair_type], self.mismatch[self.top_type]
        return self._size(i_peak, (pair_rule.width_for_sigma(pair_sigma, self.l_um),
                                   pair_rule.width_for_sigma(latch_sigma, self.l_um),
                                   top_rule.width_for_sigma(latch_sigma, self.l_um)))

    def _size(self, i_peak: float, w_min_um: tuple[float, float, float] = (0.0, 0.0, 0.0)):
        """Every device's sizing at ``i_peak``, by the fixed rules.

        :param w_min_um: the least widths, in µm, of the input devices, the
            latch's stacked devices and its top devices.
        :returns: as :func:`size_at`.
        """
        spec, model, iv, l_um = self.spec, self.model, self.iv, self.l_um
        half = i_peak / 2.0
        pair_w_min, stack_w_min, top_w_min = w_min_um
        t = {ref: self._device(ref, self.pair_type, half, PAIR_GM_ID, pair_w_min)
             for ref in PAIR}
        t.update({ref: self._device(ref, self.pair_type, half, LATCH_GM_ID, stack_w_min)
                  for ref in self.stack})
        t.update({ref: self._device(ref, self.top_type, half, LATCH_GM_ID, top_w_min)
                  for ref in self.top})
        t[TAIL] = self._switch(TAIL, self.pair_type,
                               i_peak / iv.id_per_w(self.pair_type, l_um, spec.vdd,
                                                    self.tail_vds(i_peak)), i_peak)
        r_degen = self._degeneration(i_peak)
        resistors = {ref: r_degen for ref in DEGENERATION_RESISTORS} if self.degenerated else {}

        i_on = None
        load = spec.cl
        if self.buffer:
            i_on = self._buffer_current()
            for ref in self.buffer:
                dtype = "pmos" if ref.startswith("mp") else "nmos"
                t[ref] = self._switch(ref, dtype,
                                      i_on / iv.id_per_w(dtype, l_um, spec.vdd, spec.vdd / 2), i_on)
            load = sum(model.cgs(dtype, t[f"{p}1_output_buffer"].w_um, l_um)
                       for p, dtype in (("mp", "pmos"), ("mn", "nmos")))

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

        gm_pair = model.gm(self.pair_type, pair.w_um, l_um, half)
        gm_pair /= 1.0 + gm_pair * r_degen
        state = LatchState(
            i_peak=i_peak,
            c_p=c_p_fixed + (model.cdb(self.top_type, t[RESET_INTERNAL[0]].w_um)
                             if self.resets_internal else 0.0),
            c_x=c_x_fixed + model.cdb(self.top_type, t[RESET_OUTPUTS[0]].w_um),
            gm_pair=gm_pair,
            gm_latch=(model.gm(self.pair_type, stack.w_um, l_um, half)
                      + model.gm(self.top_type, top.w_um, l_um, half)),
            vth_stack=self.vth_stack, vth_top=self.vth_top,
            resets_internal=self.resets_internal,
            r_reset_x=r_w / t[RESET_OUTPUTS[0]].w_um,
            r_reset_p=(r_w / t[RESET_INTERNAL[0]].w_um if self.resets_internal else None),
            buffer_on_current=i_on,
            sigma_pair=self._sigma(self.pair_type, pair),
            sigma_stack=self._sigma(self.pair_type, stack),
            sigma_top=self._sigma(self.top_type, top))
        return t, resistors, state

    def delay(self, i_peak: float) -> float:
        """The predicted delay in s at ``i_peak``."""
        return delay(self.size(i_peak)[2], self.spec)

    def input_cm_range(self, i_peak: float) -> tuple[float, float]:
        """The input common-mode range the headroom stack allows at ``i_peak``.

        The tail switch needs :data:`TAIL_VDS_MIN` across it.  On its side
        the input may come no closer to the rail than that plus the pair's
        ``Vgs`` and the degeneration's drop; on the other side nothing stacks
        between the input and the rail.

        :returns: ``(lowest, highest)`` common mode in V.
        """
        slack = self.tail_vds(i_peak) - TAIL_VDS_MIN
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
        """The sizing at ``i_peak``, with its predicted metrics and margins."""
        transistors, resistors, state = self.size(i_peak)
        cm_low, cm_high = self.input_cm_range(i_peak)
        metrics = {"delay_s": delay(state, self.spec), "energy_j": energy(state, self.spec),
                   "reset_s": reset_time(state, self.spec),
                   "offset_sigma_v": offset_sigma(state),
                   "input_cm_min_v": cm_low, "input_cm_max_v": cm_high,
                   "kickback_c": self.kickback_charge(transistors[PAIR[0]])}
        margins = {m.key: m.margin(metrics[m.key], self.spec) for m in COMPARATOR_METRICS
                   if getattr(self.spec, m.spec_field) is not None}
        return SizingResult(transistors=transistors, resistors=resistors, capacitors={},
                            metrics=metrics, margins=margins, solver_status="GMID")
