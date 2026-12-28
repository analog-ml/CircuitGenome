"""Size a current-starved ring VCO: the starving current, and its length.

:func:`size_vco` sizes a ring so that its predicted frequency at
``vctrl_max`` reaches ``f_high_min_hz`` with a :data:`F_MARGIN` margin, then
reads the frequency at ``vctrl_min`` from the same devices.  When that is
above ``f_low_max_hz``, it lengthens the starving devices: a longer channel
has a higher threshold, so the current, and with it the frequency, falls
further between the two control voltages.  It takes the shortest length on
the I–V table's axis that keeps ``f_low`` under its ceiling.

The rules size a current-starved ring from a closed form
(:mod:`~circuitgenome.sizer.vco.ring`) that reads its frequency about half as
high again as ngspice does.  So the predicted frequency and power are read
from the sized ring followed step by step (:mod:`.oscillation`), and the
frequency the rules aim at is corrected until the followed one lands on the
target.  A ring that does not swing rail to rail when followed has no
frequency, and its starving length is passed over.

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

A differential ring (``ring_vco_diff_*``, issue #432) is sized by the same
search over the tail devices' length, with rules of its own
(:class:`_DifferentialSizer`):

- the tail NMOS of every stage, at the starving length, passes ``I`` at
  ``Vgs = vctrl_max``;
- each of a load's two PMOS, at minimum length, passes ``I/2`` at a
  gate-source voltage of :data:`DIFF_SWING_V`, which is then the swing;
- the input devices, at minimum length, carry ``I`` at
  :data:`PAIR_OVERDRIVE_SHARE` of that swing above their threshold, so the
  swing steers the whole tail current.  When even the narrowest tail device
  passes more than the target needs, the input devices are widened instead,
  loading the ring until it slows to the target;
- the replica bias copies a stage's tail device, input device and load;
- the output buffer's PMOS input devices pass, at the swing, the current
  that moves its internal node through the supply in
  :data:`BUFFER_INPUT_SHARE` of a half-period; its mirror carries that
  current at half the supply on its gates, and its inverter is the
  single-ended ring's output inverter.

:doc:`/theory/vco_sizing` explains each rule.
"""
from __future__ import annotations

import math
from dataclasses import replace

from circuitgenome.synthesizer.models import SynthesizedCircuit

from ..devices.device_model import CURRENT_SOURCE
from ..devices.gmid_lut import GmIdLut
from ..devices.gmid_model import GmIdModel
from ..devices.iv_table import IvTable
from ..devices.thermal_noise import NOISE_GAMMA
from ..models import SizingResult, TechParams, TransistorSizing, UnsupportedTechError
from ..opamp.gmid.intent import intent_for_tech
from . import differential
from .differential import DifferentialRingState
from .models import VCO_METRICS, VcoSpec
from .oscillation import FollowedRing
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
#: ``f_high_min_hz`` by.  The followed ring (:mod:`.oscillation`) reads the
#: frequency 1–15 % high on GF180: it leaves out the capacitance between a
#: gate and a drain.
F_MARGIN = 0.2
#: How close to its target the followed frequency at ``vctrl_max`` must
#: land, as a fraction of it, and the most rounds the rules' own target is
#: corrected for it.
F_TOLERANCE, F_ROUNDS = 0.01, 5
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

#: A differential stage's swing at ``vctrl_max``, in V: the gate-source
#: voltage its load devices are sized to pass the tail current at.  It must
#: clear a PMOS threshold with room to spare, since the output buffer's
#: input devices turn on with it.
DIFF_SWING_V = 1.0
#: How far above its threshold a differential stage's input device sits when
#: it carries the whole tail current, as a share of the swing.
PAIR_OVERDRIVE_SHARE = 0.5
#: The design margin a differential ring's predicted frequency at
#: ``vctrl_max`` is sized above ``f_high_min_hz`` by.  On GF180 the two
#: differential rings measure 0.98 and 0.86 times the prediction, which the
#: current-starved rings' margin (:data:`F_MARGIN`) covers too.
DIFF_F_MARGIN = 0.2
#: The share of a half-period in which a differential ring's output buffer
#: moves its internal node through the whole supply.  Its input devices see
#: the ring's rounded waveform, not a square one, so they are on fully for
#: only part of each half-period; a tenth leaves that room.
BUFFER_INPUT_SHARE = 0.1
#: The category of a differential ring's delay cells.
DIFFERENTIAL_CELL = "differential_delay_cell"


def size_vco(circuit: SynthesizedCircuit, tech: TechParams, spec: VcoSpec) -> SizingResult:
    """Size a ring VCO, current-starved or differential, to a spec.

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
        ``vctrl_min`` under ``f_low_max_hz``, or the ring does not swing
        rail to rail over the control range at any of them.
    """
    if not (getattr(tech, "gmid_lut", None) and getattr(tech, "iv_table", None)):
        raise UnsupportedTechError(
            f"VCO sizing needs a gm/Id table and an I–V table; technology "
            f"'{tech.name}' lacks one.")
    sizer = _sizer_for(circuit, tech, spec)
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
        transistors, f_low_here, f_high, p = sizer.size(l_um)
        if f_low_here is None or f_high is None:
            continue        # it does not swing rail to rail at an end of the range
        f_low = f_low_here
        if spec.f_low_max_hz is None or f_low <= spec.f_low_max_hz:
            tuning = sizer.tuning(l_um)
            if tuning is None:
                continue    # nor somewhere between the ends
            metrics = {"f_low_hz": f_low, "f_high_hz": f_high, "power_w": p,
                       **tuning, **sizer.jitter(l_um)}
            margins = {m.key: m.margin(metrics[m.key], spec) for m in VCO_METRICS
                       if getattr(spec, m.spec_field) is not None}
            return SizingResult(transistors=transistors, resistors={}, capacitors={},
                                metrics=metrics, margins=margins, solver_status="GMID")
    # The last ring is the slowest.  With its frequency under the ceiling, or
    # no ceiling to meet, what turned every ring away is the swing.
    if f_low is None or spec.f_low_max_hz is None or f_low <= spec.f_low_max_hz:
        raise ValueError(
            f"At no starving length does the ring swing rail to rail over the whole of "
            f"vctrl = {spec.vctrl_min} V to {spec.vctrl_max} V.")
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
    return _sizer_for(circuit, tech, spec).size_states(l_um)


def _sizer_for(circuit: SynthesizedCircuit, tech: TechParams, spec: VcoSpec) -> "_Sizer":
    """The rules for a ring: a differential ring's or a current-starved one's.

    :param circuit: the VCO.
    :param tech: the technology.
    :param spec: the VCO spec.
    :returns: the sizer.
    """
    differential_ring = any(v.category == DIFFERENTIAL_CELL
                            for v in circuit.variant_map.values())
    return (_DifferentialSizer if differential_ring else _Sizer)(circuit, tech, spec)


class _Sizer:
    """The rules for one ring, technology and spec."""

    def __init__(self, circuit: SynthesizedCircuit, tech: TechParams, spec: VcoSpec):
        """Read the ring's structure and load the two tables.

        :param circuit: the VCO.
        :param tech: the technology.
        :param spec: the VCO spec.
        """
        self.circuit, self.tech, self.spec = circuit, tech, spec
        #: The sizings already worked out, by starving length, and the rings
        #: already set up to be followed, by their devices' sizes: following
        #: a ring is the slow part.
        self._sized: dict[float, tuple] = {}
        self._followed: dict[tuple, FollowedRing] = {}
        self.model = GmIdModel(tech, GmIdLut(tech.gmid_lut),
                               intent_for_tech(tech.name).role_policy())
        self.iv = IvTable(tech.iv_table)
        self.l_min = tech.length.snap(tech.length.min)
        self.stages = sorted((s for s in circuit.variant_map if s.startswith("stage")),
                             key=lambda s: int(s[len("stage"):]))
        self.starved_both = circuit.variant_map[self.stages[0]].name == "starved_inverter"

    def starving_lengths(self) -> list[float]:
        """The starving devices' candidate lengths, shortest first: the I–V
        table's length axis within the technology's range.

        :returns: the lengths in µm, shortest first.
        """
        length = self.tech.length
        return [float(l) for l in self.iv.l_axis if length.min <= l <= length.max]

    def vth(self, l_um: float) -> float:
        """The starving NMOS's threshold at ``l_um``, in V.

        :param l_um: the starving devices' length in µm.
        :returns: the threshold voltage in V.
        """
        return self.iv.vth("nmos", l_um)

    def _snap(self, w_um: float) -> float:
        """A width rounded up to the grid, at least the narrowest device.

        :param w_um: the width wanted, in µm.
        :returns: the width on the grid, in µm.
        """
        width = self.tech.width
        return width.snap_total(math.ceil(w_um / width.step - 1e-9) * width.step)

    def _device(self, ref: str, dtype: str, w_um: float, l_um: float, ids: float,
                vgs: float) -> TransistorSizing:
        """A device at a width, rounded up to the grid and split into fingers.

        :param ref: the device's reference name.
        :param dtype: ``"nmos"`` or ``"pmos"``.
        :param w_um: the width wanted, in µm, before the grid.
        :param l_um: its length in µm.
        :param ids: the current the rules sized it for, in A.
        :param vgs: the size of its gate-source voltage in V; a PMOS's is
            recorded negative.
        :returns: its sizing.
        """
        width = self.tech.width
        w_um = self._snap(w_um)
        return TransistorSizing(ref=ref, w_um=w_um, l_um=self.tech.length.snap(l_um),
                                ids_a=ids, vgs_v=vgs if dtype == "nmos" else -vgs,
                                vds_sat_v=0.0, fingers=math.ceil(w_um / width.max - 1e-9))

    def _on(self, dtype: str, l_um: float, vgs: float, vdd: float | None = None) -> float:
        """Current per µm of a device at ``vgs`` with half the supply across it.

        :param dtype: ``"nmos"`` or ``"pmos"``.
        :param l_um: the device's length in µm.
        :param vgs: the size of its gate-source voltage in V.
        :param vdd: the supply in V; the spec's when ``None``.
        :returns: the drain current per µm of width, in A/µm.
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
        :returns: the ring's state there: what the closed form reads, and
            what the ring does when it is followed.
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
        state = RingState(node_caps=caps, i_fall=i_fall, i_rise=i_rise,
                          i_bias=i_fall if self.starved_both else 0.0,
                          noise_g_fall=noise_fall, noise_g_rise=noise_rise)
        sizes = tuple((ref, size.w_um, size.l_um) for ref, size in transistors.items())
        if sizes not in self._followed:
            self._followed[sizes] = FollowedRing(self.circuit, transistors, self.tech,
                                                 self.iv, self.spec.cl)
        return replace(state, followed=self._followed[sizes].oscillate(
            vctrl, vdd, frequency(state, vdd)))

    def _noise_g_per_w(self, dtype: str, l_um: float, vgs: float, vdd: float) -> float:
        """Noise conductance ``γ·gm + gds`` per µm of a device at ``vgs`` with
        half the supply across it: the I–V table's slopes over ``vgs`` and
        over ``vds`` there.

        :param dtype: ``"nmos"`` or ``"pmos"``.
        :param l_um: the device's length in µm.
        :param vgs: the size of its gate-source voltage in V.
        :param vdd: the supply in V.
        :returns: the noise conductance per µm of width, in S/µm.
        """
        def current(d_vgs: float, d_vds: float) -> float:
            """Current per µm of the device a little off its bias point.

            :param d_vgs: how far the gate-source voltage is moved, in V.
            :param d_vds: how far the drain-source voltage is moved, in V.
            :returns: the drain current per µm of width, in A/µm.
            """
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
            ``supply_pushing_hz_per_v``; ``None`` when the ring has no
            frequency at one of those points.
        """
        spec = self.spec
        transistors, high, _ = self.size_states(l_um)
        caps = high.node_caps

        def f(vctrl: float, vdd: float) -> float | None:
            """The sized ring's frequency at a control voltage and a supply.

            :param vctrl: the control voltage in V.
            :param vdd: the supply in V.
            :returns: the frequency in Hz; ``None`` when the ring has none
                there.
            """
            return self._frequency(self._state(transistors, caps, vctrl, vdd), vdd)

        grid = tuning_grid(spec)
        curve = [f(v, spec.vdd) for v in grid]
        supplies = [f(spec.vctrl_max, spec.vdd * (1.0 + sign * SUPPLY_STEP))
                    for sign in (-1.0, 1.0)]
        if None in curve or None in supplies:
            return None
        kvco, linearity = tuning_gain(grid, curve)
        return {"kvco_hz_per_v": kvco, "kvco_linearity": linearity,
                "supply_pushing_hz_per_v": supply_sensitivity(*supplies, spec.vdd)}

    def jitter(self, l_um: float) -> dict[str, float]:
        """The predicted period jitter and phase noise at ``vctrl_max``, at a
        starving length (:func:`~.ring.period_jitter`, :func:`~.ring.phase_noise`).

        :param l_um: the starving devices' length in µm.
        :returns: ``period_jitter_s`` and ``phase_noise_dbc_hz``.
        """
        _transistors, high, _low = self.size_states(l_um)
        vdd = self.spec.vdd
        sigma = self._period_jitter(high, vdd)
        return {"period_jitter_s": sigma,
                "phase_noise_dbc_hz": phase_noise(sigma, self._frequency(high, vdd),
                                                  self.spec.phase_noise_offset_hz)}

    def _frequency(self, state, vdd: float) -> float | None:
        """The followed ring's frequency in Hz for a state; ``None`` when it
        does not swing rail to rail there.

        :param state: the ring's state at a control voltage and a supply
            (:meth:`_state`).
        :param vdd: the supply in V; not read here, the ring was followed
            at it.
        :returns: the frequency in Hz, or ``None``.
        """
        return state.followed.frequency_hz

    def _power(self, state, vdd: float) -> float | None:
        """The followed ring's power in W for a state; ``None`` with no
        frequency.

        :param state: the ring's state at a control voltage and a supply
            (:meth:`_state`).
        :param vdd: the supply in V; not read here, the ring was followed
            at it.
        :returns: the power drawn from the supply in W, or ``None``.
        """
        return state.followed.power_w

    def _period_jitter(self, state, vdd: float) -> float:
        """The period jitter in s for a state: the closed form's
        (:func:`~.ring.period_jitter`) as a share of the closed form's own
        period, times the followed ring's period.  An edge that takes longer
        gathers noise for longer.

        :param state: the ring's state at a control voltage and a supply
            (:meth:`_state`); the followed ring must have a frequency there.
        :param vdd: the supply in V.
        :returns: the period jitter in s, one standard deviation.
        """
        return period_jitter(state, vdd) * frequency(state, vdd) / state.followed.frequency_hz

    def _ring(self, l_um: float, target: float):
        """The starving current, the device widths and the node capacitances
        at a starving length.

        The ring needs the current that switches its nodes at the target
        frequency, and the inverters are sized from that current: a fixed
        point.  When even the narrowest starving device passes more than that,
        the starving device stays at the narrowest width and the inverters are
        widened instead, loading the ring until it slows to the target.

        :param l_um: the starving devices' length in µm.
        :param target: the frequency at ``vctrl_max`` the closed form
            (:func:`~.ring.frequency`) is to read, in Hz.
        :returns: ``(current in A, starving width, {dtype: inverter width},
            node capacitances)``; the buffer's widths and current are left in
            ``self.w_buffer`` and ``self.i_buffer``.
        """
        spec, model, l_min = self.spec, self.model, self.l_min
        vdd, n = spec.vdd, len(self.stages)
        self.i_buffer = spec.cl * (vdd / 2) / (BUFFER_SHARE * 0.5 / target)
        self.w_buffer = {d: self._snap(self.i_buffer / self._on(d, l_min, vdd))
                         for d in ("nmos", "pmos")}
        c_buffer = sum(model.cgs(d, w, l_min) for d, w in self.w_buffer.items())
        on = {d: self._on(d, l_min, vdd) for d in ("nmos", "pmos")}
        floor = self.tech.width.min * self._on("nmos", l_um, spec.vctrl_max)

        def caps_for(w_inv):
            """The ring's node capacitances with inverters of given widths.

            :param w_inv: ``{dtype: inverter width in µm}``.
            :returns: the capacitance on each ring node in F, the buffer's
                gates included on the first.
            """
            c_node = sum(model.cdb(d, w) + model.cgs(d, w, l_min) for d, w in w_inv.items())
            return (c_node + c_buffer,) + (c_node,) * (n - 1)

        def needed(caps, current, w_inv):
            """The starving current the ring needs to run at the target.

            :param caps: the capacitance on each ring node in F.
            :param current: the starving current assumed so far, in A.
            :param w_inv: ``{dtype: inverter width in µm}``.
            :returns: the current in A that switches these nodes at the
                target frequency.
            """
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

        :param l_um: the starving devices' length in µm.
        :returns: ``(transistors, f_low, f_high, power at vctrl_max)``.
        """
        transistors, high, low = self.size_states(l_um)
        vdd = self.spec.vdd
        return (transistors, self._frequency(low, vdd), self._frequency(high, vdd),
                self._power(high, vdd))

    def size_states(self, l_um: float):
        """Every device's sizing at a starving length: see :func:`size_at`.

        The rules size the ring for a frequency the closed form reads.  The
        sized ring is then followed, and the rules' target moved by as much
        as the followed frequency at ``vctrl_max`` is off ``f_high_min_hz``
        plus :data:`F_MARGIN`, until it lands within :data:`F_TOLERANCE` of
        it or :data:`F_ROUNDS` are spent.

        :param l_um: the starving devices' length in µm.
        :returns: ``(transistors, state at vctrl_max, state at vctrl_min)``,
            as :func:`size_at` returns them; the same objects for the same
            length.
        """
        if l_um not in self._sized:
            spec = self.spec
            goal = target = spec.f_high_min_hz * (1.0 + F_MARGIN)
            for _ in range(F_ROUNDS):
                sizing = self._by_the_rules(l_um, target)
                followed = self._frequency(sizing[1], spec.vdd)
                if followed is None or abs(followed / goal - 1.0) <= F_TOLERANCE:
                    break
                target *= goal / followed
            self._sized[l_um] = sizing
        return self._sized[l_um]

    def _by_the_rules(self, l_um: float, target: float):
        """Every device's sizing at a starving length, for one target of the
        closed form.

        :param l_um: the starving devices' length in µm.
        :param target: the frequency at ``vctrl_max`` the closed form is to
            read, in Hz.
        :returns: as :func:`size_at`.
        """
        spec, model, l_min = self.spec, self.model, self.l_min
        vdd = spec.vdd
        current, w_starve, w_inv, caps = self._ring(l_um, target)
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


class _DifferentialSizer(_Sizer):
    """The rules for a differential ring of symmetric-load stages."""

    #: The device refs of one stage; the replica bias has the tail, one pair
    #: device and two loads of them.
    TAIL, PAIR, LOADS = "mn1", ("mn2", "mn3"), ("mp1", "mp2", "mp3", "mp4")

    def _load_current(self, vsg: float) -> float:
        """Current per µm of a load PMOS with ``vsg`` on its gate and across
        it: the diode-connected one's, and the gated one's at the bottom of
        the swing.

        :param vsg: the source-gate voltage, and the voltage across the
            device, in V.
        :returns: the drain current per µm of width, in A/µm.
        """
        return self.iv.id_per_w("pmos", self.l_min, vsg, vsg)

    def _swing(self, current: float, w_load: float) -> float:
        """The swing a load makes of a current: the gate-source voltage at
        which its two PMOS pass it between them.

        :param current: the tail current in A.
        :param w_load: each load PMOS's width in µm.
        :returns: the swing in V, at most the supply.
        """
        low, high = 0.0, self.spec.vdd
        for _ in range(40):
            middle = (low + high) / 2.0
            if 2.0 * w_load * self._load_current(middle) < current:
                low = middle
            else:
                high = middle
        return high

    def _cell(self, l_um: float):
        """The tail current, the stage's widths and the node capacitances at
        a tail length: the fixed point of :meth:`_Sizer._ring`, with the
        input devices in the inverters' place.

        :param l_um: the tail devices' length in µm.
        :returns: ``(current in A, {ref: width} for one stage, buffer input
            width, node capacitances)``; the output inverter's widths and
            current are left in ``self.w_buffer`` and ``self.i_buffer``.
        """
        spec, model, l_min = self.spec, self.model, self.l_min
        vdd, n = spec.vdd, len(self.stages)
        target = spec.f_high_min_hz * (1.0 + DIFF_F_MARGIN)
        self.i_buffer = spec.cl * (vdd / 2) / (BUFFER_SHARE * 0.5 / target)
        self.w_buffer = {d: self._snap(self.i_buffer / self._on(d, l_min, vdd))
                         for d in ("nmos", "pmos")}
        # The buffer's internal node carries the inverter's gates; its input
        # devices must swing it through the supply in a share of a half-period.
        c_internal = sum(model.cgs(d, w, l_min) for d, w in self.w_buffer.items())
        i_input = c_internal * vdd / (BUFFER_INPUT_SHARE * 0.5 / target)
        w_input = self._snap(i_input / self._load_current(DIFF_SWING_V))
        pair_vgs = self.iv.vth("nmos", l_min) + PAIR_OVERDRIVE_SHARE * DIFF_SWING_V
        floor = self.tech.width.min * self._on("nmos", l_um, spec.vctrl_max)

        def widths(current, scale):
            """A stage's load and input widths for a tail current.

            :param current: the tail current in A.
            :param scale: how many times wider than their rule the input
                devices are made.
            :returns: ``{"load": width, "pair": width}`` in µm, on the grid.
            """
            return {"load": self._snap(current / 2.0 / self._load_current(DIFF_SWING_V)),
                    "pair": self._snap(scale * current / self._on("nmos", l_min, pair_vgs))}

        def caps_for(w):
            """The ring's node capacitances with a stage's widths.

            :param w: the widths ``widths`` returned, in µm.
            :returns: the capacitance on one output of each stage in F, the
                buffer's input gate included on the first.
            """
            # One output: its own input device's drain, its load's two drains
            # and the diode's gate, and the next stage's input gate.
            c_node = (model.cdb("nmos", w["pair"]) + 2.0 * model.cdb("pmos", w["load"])
                      + model.cgs("pmos", w["load"], l_min)
                      + model.cgs("nmos", w["pair"], l_min))
            return (c_node + model.cgs("pmos", w_input, l_min),) + (c_node,) * (n - 1)

        def needed(caps):
            """The tail current the ring needs to run at the target.

            :param caps: the capacitance on one output of each stage in F.
            :returns: the tail current in A.
            """
            # The tail current that switches these nodes at the target.
            return target * 2.0 * math.log(2.0) * sum(caps) * DIFF_SWING_V

        current, scale = floor, 1.0
        for _ in range(_ROUNDS):
            w = widths(current, scale)
            caps = caps_for(w)
            want = needed(caps)
            if want >= floor or scale > 1.0:
                if scale == 1.0:
                    current = want
                else:   # widen the input devices until the nodes need the floor current
                    scale *= floor / want
            else:
                current, scale = floor, scale * floor / want
        w["tail"] = max(current / self._on("nmos", l_um, spec.vctrl_max), self.tech.width.min)
        return current, w, w_input, caps

    def size_states(self, l_um: float):
        """Every device's sizing at a tail length: see :func:`size_at`.

        :param l_um: the tail devices' length in µm.
        :returns: ``(transistors, state at vctrl_max, state at vctrl_min)``.
        """
        spec, l_min = self.spec, self.l_min
        vdd = spec.vdd
        current, w, w_input, caps = self._cell(l_um)
        pair_vgs = self.iv.vth("nmos", l_min) + PAIR_OVERDRIVE_SHARE * DIFF_SWING_V

        def stage(slot: str, pair: tuple[str, ...], loads: tuple[str, ...]):
            """The tail, input and load devices of a stage or of the replica.

            :param slot: the slot the devices belong to, a stage's name or
                ``"bias"``; it ends each device's ref.
            :param pair: the ref prefixes of its input devices.
            :param loads: the ref prefixes of its load devices.
            :returns: ``{ref: sizing}`` for the slot's devices.
            """
            sized = {f"{self.TAIL}_{slot}": self._device(
                f"{self.TAIL}_{slot}", "nmos", w["tail"], l_um, current, spec.vctrl_max)}
            for ref in pair:
                sized[f"{ref}_{slot}"] = self._device(f"{ref}_{slot}", "nmos", w["pair"],
                                                      l_min, current, pair_vgs)
            for ref in loads:
                sized[f"{ref}_{slot}"] = self._device(f"{ref}_{slot}", "pmos", w["load"],
                                                      l_min, current / 2.0, DIFF_SWING_V)
            return sized

        t: dict[str, TransistorSizing] = {}
        for slot in self.stages:
            t.update(stage(slot, self.PAIR, self.LOADS))
        t.update(stage("bias", self.PAIR[:1], self.LOADS[:2]))
        i_input = w_input * self._load_current(DIFF_SWING_V)
        for ref in ("mp1_buffer", "mp2_buffer"):
            t[ref] = self._device(ref, "pmos", w_input, l_min, i_input, DIFF_SWING_V)
        w_mirror = i_input / self._on("nmos", l_min, vdd / 2)
        for ref in ("mn1_buffer", "mn2_buffer"):
            t[ref] = self._device(ref, "nmos", w_mirror, l_min, i_input, vdd / 2)
        t["mp3_buffer"] = self._device("mp3_buffer", "pmos", self.w_buffer["pmos"], l_min,
                                       self.i_buffer, vdd)
        t["mn3_buffer"] = self._device("mn3_buffer", "nmos", self.w_buffer["nmos"], l_min,
                                       self.i_buffer, vdd)
        return (t, self._state(t, caps, spec.vctrl_max, vdd),
                self._state(t, caps, spec.vctrl_min, vdd))

    def _state(self, transistors: dict[str, TransistorSizing], caps: tuple[float, ...],
               vctrl: float, vdd: float) -> DifferentialRingState:
        """What the differential ring's models read of the sized ring at a
        control voltage and a supply.

        The buffer's input devices mirror a load's: each passes its share of
        the tail current while its ring output is low, half the time.  Its
        internal node carries the output inverter's two gates.

        :param transistors: the ring's sizing.
        :param caps: its node capacitances.
        :param vctrl: the control voltage in V.
        :param vdd: the supply in V.
        :returns: the ring's state there.
        """
        model, l_min = self.model, self.l_min
        tail, load = transistors["mn1_stage1"], transistors["mp1_stage1"]
        pair, buffer_in = transistors["mn2_stage1"], transistors["mp1_buffer"]
        mirror, inverter = transistors["mn1_buffer"], ("mn3_buffer", "mp3_buffer")
        current = tail.w_um * self._on("nmos", tail.l_um, vctrl, vdd)
        # A buffer input device mirrors a load's: its share of the tail
        # current, while its ring output is low.
        i_buffer = current * buffer_in.w_um / (2.0 * load.w_um)
        noise_g_buffer = NOISE_GAMMA * (
            2.0 * model.gm("pmos", buffer_in.w_um, l_min, i_buffer)
            + 2.0 * model.gm("nmos", mirror.w_um, l_min, i_buffer))
        return DifferentialRingState(
            node_caps=caps, i_tail=current, swing_v=self._swing(current, load.w_um),
            i_static=current + i_buffer,
            noise_g_stage=(
                tail.w_um * self._noise_g_per_w("nmos", tail.l_um, vctrl, vdd)
                + 2.0 * NOISE_GAMMA * model.gm("nmos", pair.w_um, l_min, current / 2.0)),
            buffer_cap=sum(model.cgs("nmos" if ref.startswith("mn") else "pmos",
                                     transistors[ref].w_um, l_min) for ref in inverter),
            i_buffer=i_buffer, noise_g_buffer=noise_g_buffer)

    def _frequency(self, state, vdd: float) -> float:
        """The differential model's frequency in Hz (:func:`~.differential.frequency`).

        :param state: the ring's state at a control voltage and a supply
            (:meth:`_state`).
        :param vdd: the supply in V; not read here, the state holds what the
            model needs.
        :returns: the frequency in Hz.
        """
        return differential.frequency(state)

    def _power(self, state, vdd: float) -> float:
        """The differential model's power in W (:func:`~.differential.power`).

        :param state: the ring's state at a control voltage and a supply
            (:meth:`_state`).
        :param vdd: the supply in V.
        :returns: the power drawn from the supply in W.
        """
        return differential.power(state, vdd, self.spec.cl)

    def _period_jitter(self, state, vdd: float) -> float:
        """The differential model's period jitter in s
        (:func:`~.differential.period_jitter`).

        :param state: the ring's state at a control voltage and a supply
            (:meth:`_state`).
        :param vdd: the supply in V.
        :returns: the period jitter in s, one standard deviation.
        """
        return differential.period_jitter(state, vdd)
