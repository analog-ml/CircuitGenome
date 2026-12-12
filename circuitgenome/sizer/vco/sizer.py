"""Size a current-starved ring VCO: the starving current, and its length.

:func:`size_vco` sizes a ring so that its predicted frequency at
``vctrl_max`` reaches ``f_high_min_hz`` with a :data:`F_MARGIN` margin, then
reads the frequency at ``vctrl_min`` from the same devices.  When that is
above ``f_low_max_hz``, it lengthens the starving devices: a longer channel
has a higher threshold, so the current, and with it the frequency, falls
further between the two control voltages.  It takes the shortest length on
the I–V table's axis that keeps ``f_low`` under its ceiling.

The rules (:func:`size_at`), all from the I–V table at the stated bias:

- the starving NMOS, at the starving length, passes ``I`` at
  ``Vgs = vctrl_max`` with ``vdd/2`` across it, ``I`` being what the ring
  needs to switch at the target frequency;
- the inverters, at minimum length, carry :data:`INVERTER_RATIO` times ``I``
  when fully on, so the starving device sets the current.  When even the
  narrowest starving device passes more than the target needs (a slow target
  at a high supply), the starving device stays at the narrowest width and the
  inverters are widened instead, loading the ring until it slows to the
  target;
- on a ring starved on both rails, the bias branch's NMOS copies the starving
  NMOS, and its PMOS diode, at gm/Id :data:`MIRROR_GM_ID`, sets ``vbp`` for
  PMOS starving devices of the same size;
- the output inverter swings ``cl`` through half the supply in
  :data:`BUFFER_SHARE` of a half-period.

:doc:`/theory/vco_sizing` explains each rule.
"""
from __future__ import annotations

import math

from circuitgenome.synthesizer.models import SynthesizedCircuit

from ..devices.device_model import CURRENT_SOURCE
from ..devices.gmid_lut import GmIdLut
from ..devices.gmid_model import GmIdModel
from ..devices.iv_table import IvTable
from ..devices.thermal_noise import NOISE_GAMMA
from ..models import SizingResult, TechParams, TransistorSizing, UnsupportedTechError
from ..opamp.gmid.intent import intent_for_tech
from .models import VCO_METRICS, VcoSpec
from .ring import (
    SUPPLY_STEP,
    RingState,
    frequency,
    period_jitter,
    phase_noise,
    power,
    supply_sensitivity,
    tuning_gain,
    tuning_grid,
)

#: The design margin the predicted frequency at ``vctrl_max`` is sized above
#: ``f_high_min_hz`` by.  The ring model reads the frequency high: on GF180
#: rings measure 0.6–0.8 times the prediction (at worst 0.37), from the
#: inverter in series with the starving device and the starving device's true
#: drain voltage (#423).  Sizing 70 % above the bound lands the measured
#: frequency on it; a better model would let the margin shrink.
F_MARGIN = 0.7
#: Half the voltage step a device's ``gm`` and ``gds`` are read over on the
#: I–V table, in V.
SLOPE_STEP_V = 0.01
#: An inverter's on-current over the starving current: enough that the
#: starving device, not the inverter, limits the current.
INVERTER_RATIO = 4.0
#: The gm/Id of the bias branch's PMOS diode and the PMOS starving devices it
#: mirrors into, in 1/V: strong inversion, a modest ``Vgs``.
MIRROR_GM_ID = 6.0
#: The share of a half-period the output inverter may take to swing ``cl``
#: through half the supply.
BUFFER_SHARE = 0.25
#: How far above the starving device's threshold ``vctrl_min`` must sit, in V,
#: for the ring to oscillate there.
VTH_MARGIN = 0.1
#: Rounds of the fixed point between the current and the node capacitances.
_ROUNDS = 20


def size_vco(circuit: SynthesizedCircuit, tech: TechParams, spec: VcoSpec) -> SizingResult:
    """Size a current-starved ring VCO to a spec.

    :param circuit: a VCO, as ``synthesize(circuit_type="vco")`` builds it.
    :param tech: the technology; it must have a gm/Id table and an I–V table.
    :param spec: the VCO spec.
    :returns: every device's sizing and the predicted metrics, keyed by
        :data:`~.models.VCO_METRICS`; the tuning gain, the linearity, the
        supply sensitivity, the period jitter and the phase noise are
        predicted but not sized to.  ``bias_feasible``
        is ``False``, with
        no sizing, when ``vctrl_min`` does not turn the starving device on at
        the shortest length.
    :raises UnsupportedTechError: when ``tech`` lacks either table.
    :raises ValueError: when no starving length keeps the frequency at
        ``vctrl_min`` under ``f_low_max_hz``.
    """
    if not (getattr(tech, "gmid_lut", None) and getattr(tech, "iv_table", None)):
        raise UnsupportedTechError(
            f"VCO sizing needs a gm/Id table and an I–V table; technology "
            f"'{tech.name}' lacks one.")
    sizer = _Sizer(circuit, tech, spec)
    lengths = sizer.starving_lengths()
    on_at = sizer.vth(lengths[0]) + VTH_MARGIN
    if spec.vctrl_min < on_at:
        return SizingResult(
            transistors={}, resistors={}, capacitors={}, metrics={}, margins={},
            solver_status="GMID", bias_feasible=False,
            warnings=[f"vctrl_min = {spec.vctrl_min} V does not turn the starving NMOS on: "
                      f"it needs {on_at:.2f} V (threshold plus {VTH_MARGIN} V)"])
    f_low = None
    for l_um in lengths:
        if spec.vctrl_min < sizer.vth(l_um) + VTH_MARGIN:
            break
        transistors, f_low, f_high, p = sizer.size(l_um)
        if spec.f_low_max_hz is None or f_low <= spec.f_low_max_hz:
            metrics = {"f_low_hz": f_low, "f_high_hz": f_high, "power_w": p,
                       **sizer.tuning(l_um), **sizer.jitter(l_um)}
            margins = {m.key: m.margin(metrics[m.key], spec) for m in VCO_METRICS
                       if getattr(spec, m.spec_field) is not None}
            return SizingResult(transistors=transistors, resistors={}, capacitors={},
                                metrics=metrics, margins=margins, solver_status="GMID")
    raise ValueError(
        f"No starving length keeps the frequency at vctrl_min = {spec.vctrl_min} V under "
        f"{spec.f_low_max_hz / 1e6:g} MHz: the lowest reached is {f_low / 1e6:.0f} MHz.")


def size_at(circuit: SynthesizedCircuit, tech: TechParams, spec: VcoSpec,
            l_um: float) -> tuple[dict[str, TransistorSizing], RingState, RingState]:
    """Size every device of a ring with its starving devices at one length.

    :param circuit: the VCO.
    :param tech: the technology.
    :param spec: the VCO spec.
    :param l_um: the starving devices' length in µm.
    :returns: ``(transistors, state at vctrl_max, state at vctrl_min)``.
    """
    return _Sizer(circuit, tech, spec).size_states(l_um)


class _Sizer:
    """The rules for one ring, technology and spec."""

    def __init__(self, circuit: SynthesizedCircuit, tech: TechParams, spec: VcoSpec):
        """Read the ring's structure and load the two tables.

        :param circuit: the VCO.
        :param tech: the technology.
        :param spec: the VCO spec.
        """
        self.tech, self.spec = tech, spec
        self.model = GmIdModel(tech, GmIdLut(tech.gmid_lut),
                               intent_for_tech(tech.name).role_policy())
        self.iv = IvTable(tech.iv_table)
        self.l_min = tech.length.snap(tech.length.min)
        self.stages = sorted((s for s in circuit.variant_map if s.startswith("stage")),
                             key=lambda s: int(s[len("stage"):]))
        self.starved_both = circuit.variant_map[self.stages[0]].name == "starved_inverter"

    def starving_lengths(self) -> list[float]:
        """The starving devices' candidate lengths, shortest first: the I–V
        table's length axis within the technology's range."""
        length = self.tech.length
        return [float(l) for l in self.iv.l_axis if length.min <= l <= length.max]

    def vth(self, l_um: float) -> float:
        """The starving NMOS's threshold at ``l_um``, in V."""
        return self.iv.vth("nmos", l_um)

    def _snap(self, w_um: float) -> float:
        """A width rounded up to the grid, at least the narrowest device."""
        width = self.tech.width
        return width.snap_total(math.ceil(w_um / width.step - 1e-9) * width.step)

    def _device(self, ref: str, dtype: str, w_um: float, l_um: float, ids: float,
                vgs: float) -> TransistorSizing:
        """A device at a width, rounded up to the grid and split into fingers."""
        width = self.tech.width
        w_um = self._snap(w_um)
        return TransistorSizing(ref=ref, w_um=w_um, l_um=self.tech.length.snap(l_um),
                                ids_a=ids, vgs_v=vgs if dtype == "nmos" else -vgs,
                                vds_sat_v=0.0, fingers=math.ceil(w_um / width.max - 1e-9))

    def _on(self, dtype: str, l_um: float, vgs: float, vdd: float | None = None) -> float:
        """Current per µm of a device at ``vgs`` with half the supply across it.

        :param vdd: the supply in V; the spec's when ``None``.
        """
        return self.iv.id_per_w(dtype, l_um, vgs, (vdd or self.spec.vdd) / 2)

    def _state(self, transistors: dict[str, TransistorSizing], caps: tuple[float, ...],
               vctrl: float, vdd: float) -> RingState:
        """What the frequency and power models read of the sized ring at a
        control voltage and a supply.

        :param transistors: the ring's sizing.
        :param caps: its node capacitances.
        :param vctrl: the control voltage in V.
        :param vdd: the supply in V.
        :returns: the ring's state there.
        """
        starving = transistors["mn1_stage1"]
        i_fall = starving.w_um * self._on("nmos", starving.l_um, vctrl, vdd)
        noise_fall = starving.w_um * self._noise_g_per_w("nmos", starving.l_um, vctrl, vdd)
        if self.starved_both:
            # The PMOS starving device mirrors the same current.
            mirror = transistors["mp1_stage1"]
            i_rise = i_fall
            noise_rise = (
                NOISE_GAMMA * self.model.gm("pmos", mirror.w_um, mirror.l_um, i_rise)
                + self.model.gds("pmos", mirror.w_um, mirror.l_um, i_rise, vds=vdd / 2))
        else:
            pull_up = transistors["mp2_stage1"]
            i_rise = pull_up.w_um * self._on("pmos", self.l_min, vdd, vdd)
            noise_rise = pull_up.w_um * self._noise_g_per_w("pmos", self.l_min, vdd, vdd)
        return RingState(node_caps=caps, i_fall=i_fall, i_rise=i_rise,
                         i_bias=i_fall if self.starved_both else 0.0,
                         noise_g_fall=noise_fall, noise_g_rise=noise_rise)

    def _noise_g_per_w(self, dtype: str, l_um: float, vgs: float, vdd: float) -> float:
        """Noise conductance ``γ·gm + gds`` per µm of a device at ``vgs`` with
        half the supply across it: the I–V table's slopes over ``vgs`` and
        over ``vds`` there.

        :param vdd: the supply in V.
        """
        def current(d_vgs: float, d_vds: float) -> float:
            return self.iv.id_per_w(dtype, l_um, vgs + d_vgs, vdd / 2 + d_vds)

        gm = (current(SLOPE_STEP_V, 0.0) - current(-SLOPE_STEP_V, 0.0)) / (2 * SLOPE_STEP_V)
        gds = (current(0.0, SLOPE_STEP_V) - current(0.0, -SLOPE_STEP_V)) / (2 * SLOPE_STEP_V)
        return NOISE_GAMMA * gm + gds

    def tuning(self, l_um: float) -> dict[str, float]:
        """The predicted tuning gain, linearity and supply sensitivity at a
        starving length.

        The frequency model is read along the tuning grid
        (:func:`~.ring.tuning_grid`) at the spec's supply, and at
        ``vctrl_max`` with the supply :data:`~.ring.SUPPLY_STEP` either side
        of it.

        :param l_um: the starving devices' length in µm.
        :returns: ``kvco_hz_per_v``, ``kvco_linearity`` and
            ``supply_pushing_hz_per_v``.
        """
        spec = self.spec
        transistors, high, _ = self.size_states(l_um)
        caps = high.node_caps

        def f(vctrl: float, vdd: float) -> float:
            return frequency(self._state(transistors, caps, vctrl, vdd), vdd)

        grid = tuning_grid(spec)
        kvco, linearity = tuning_gain(grid, [f(v, spec.vdd) for v in grid])
        pushing = supply_sensitivity(f(spec.vctrl_max, spec.vdd * (1.0 - SUPPLY_STEP)),
                                     f(spec.vctrl_max, spec.vdd * (1.0 + SUPPLY_STEP)),
                                     spec.vdd)
        return {"kvco_hz_per_v": kvco, "kvco_linearity": linearity,
                "supply_pushing_hz_per_v": pushing}

    def jitter(self, l_um: float) -> dict[str, float]:
        """The predicted period jitter and phase noise at ``vctrl_max``, at a
        starving length (:func:`~.ring.period_jitter`, :func:`~.ring.phase_noise`).

        :param l_um: the starving devices' length in µm.
        :returns: ``period_jitter_s`` and ``phase_noise_dbc_hz``.
        """
        _transistors, high, _low = self.size_states(l_um)
        vdd = self.spec.vdd
        sigma = period_jitter(high, vdd)
        return {"period_jitter_s": sigma,
                "phase_noise_dbc_hz": phase_noise(sigma, frequency(high, vdd),
                                                  self.spec.phase_noise_offset_hz)}

    def _ring(self, l_um: float):
        """The starving current, the device widths and the node capacitances
        at a starving length.

        The ring needs the current that switches its nodes at the target
        frequency, and the inverters are sized from that current: a fixed
        point.  When even the narrowest starving device passes more than that,
        the starving device stays at the narrowest width and the inverters are
        widened instead, loading the ring until it slows to the target.

        :param l_um: the starving devices' length in µm.
        :returns: ``(current in A, starving width, {dtype: inverter width},
            node capacitances)``; the buffer's widths and current are left in
            ``self.w_buffer`` and ``self.i_buffer``.
        """
        spec, model, l_min = self.spec, self.model, self.l_min
        vdd, n = spec.vdd, len(self.stages)
        target = spec.f_high_min_hz * (1.0 + F_MARGIN)
        self.i_buffer = spec.cl * (vdd / 2) / (BUFFER_SHARE * 0.5 / target)
        self.w_buffer = {d: self._snap(self.i_buffer / self._on(d, l_min, vdd))
                         for d in ("nmos", "pmos")}
        c_buffer = sum(model.cgs(d, w, l_min) for d, w in self.w_buffer.items())
        on = {d: self._on(d, l_min, vdd) for d in ("nmos", "pmos")}
        floor = self.tech.width.min * self._on("nmos", l_um, spec.vctrl_max)

        def caps_for(w_inv):
            c_node = sum(model.cdb(d, w) + model.cgs(d, w, l_min) for d, w in w_inv.items())
            return (c_node + c_buffer,) + (c_node,) * (n - 1)

        def needed(caps, current, w_inv):
            # The current that switches these nodes at the target: the pull-up
            # is the starving current too, or the inverter PMOS's on-current.
            rise = current if self.starved_both else w_inv["pmos"] * on["pmos"]
            return target * sum(caps) * (vdd / 2) * (1.0 + current / rise)

        current = floor
        scale = 1.0
        for _ in range(_ROUNDS):
            w_inv = {d: self._snap(scale * INVERTER_RATIO * current / on[d]) for d in on}
            caps = caps_for(w_inv)
            want = needed(caps, current, w_inv)
            if want >= floor or scale > 1.0:
                if scale == 1.0:
                    current = want
                else:   # widen the inverters until the nodes need the floor current
                    scale *= floor / want
            else:
                current, scale = floor, scale * floor / want
        w_starve = max(current / self._on("nmos", l_um, spec.vctrl_max), self.tech.width.min)
        return current, w_starve, w_inv, caps

    def size(self, l_um: float):
        """The sizing at a starving length, with its predicted frequencies and power.

        :returns: ``(transistors, f_low, f_high, power at vctrl_max)``.
        """
        transistors, high, low = self.size_states(l_um)
        vdd = self.spec.vdd
        return (transistors, frequency(low, vdd), frequency(high, vdd),
                power(high, vdd, self.spec.cl))

    def size_states(self, l_um: float):
        """Every device's sizing at a starving length: see :func:`size_at`."""
        spec, model, l_min = self.spec, self.model, self.l_min
        vdd = spec.vdd
        current, w_starve, w_inv, caps = self._ring(l_um)
        w_buffer, i_buffer = self.w_buffer, self.i_buffer

        t: dict[str, TransistorSizing] = {}
        for stage in self.stages:
            t[f"mn1_{stage}"] = self._device(f"mn1_{stage}", "nmos", w_starve, l_um,
                                             current, spec.vctrl_max)
            t[f"mn2_{stage}"] = self._device(f"mn2_{stage}", "nmos", w_inv["nmos"], l_min,
                                             current, vdd)
            t[f"mp2_{stage}"] = self._device(f"mp2_{stage}", "pmos", w_inv["pmos"], l_min,
                                             current, vdd)
        if self.starved_both:
            geom = model.geometry_for("pmos", current, CURRENT_SOURCE,
                                      gm_id=MIRROR_GM_ID, l_um=l_um)
            vgs_p = model.lut.vgs("pmos", MIRROR_GM_ID, l_um)
            for stage in self.stages:
                t[f"mp1_{stage}"] = self._device(f"mp1_{stage}", "pmos", geom.w_um, l_um,
                                                 current, vgs_p)
            t["mn1_bias"] = self._device("mn1_bias", "nmos", w_starve, l_um, current,
                                         spec.vctrl_max)
            t["mp1_bias"] = self._device("mp1_bias", "pmos", geom.w_um, l_um, current, vgs_p)
        for d, ref in (("nmos", "mn1_buffer"), ("pmos", "mp1_buffer")):
            t[ref] = self._device(ref, d, w_buffer[d], l_min, i_buffer, vdd)

        return (t, self._state(t, caps, spec.vctrl_max, vdd),
                self._state(t, caps, spec.vctrl_min, vdd))
