"""Size a sample-and-hold: the follower by the op-amp sizer, then the
sampling switch and the hold capacitor.

:func:`size_sample_hold` takes a sample-and-hold circuit and a
:class:`~.models.SampleHoldSpec`.

1. **The follower** is the circuit's op-amp, sized by the op-amp sizer
   (:mod:`~circuitgenome.sizer.opamp.embedded`) to rest with its input and
   its output at the middle of the input range, driving the spec's load
   (:func:`opamp_spec`).
2. **The switch and the hold capacitor** pull against each other.  A wide
   switch conducts well, so the capacitor charges fast; but it holds more
   charge in its channel, and dumps part of it on the capacitor as it opens:
   the *pedestal*.  A large capacitor dilutes that charge and charges more
   slowly.  The capacitor starts at :data:`HOLD_FLOOR_F`, the switch is made
   as wide as the acquisition bound needs (:func:`switch_widths`), and the
   capacitor is raised only when that brings the pedestal inside its bound
   (:func:`size_switch_and_capacitor`).
3. **The predictions.**  The tracking error, the acquisition time and the
   power come from the sized circuit followed with its switch closed
   (:mod:`~circuitgenome.sizer.sample_hold.tracking`); the pedestal from the
   charge the switch holds (:func:`pedestal`).
"""
from __future__ import annotations

import math
from dataclasses import replace

from circuitgenome.synthesizer.models import Device, SynthesizedCircuit

from ..devices.device_model import body_vth_shift, mosfet_params
from ..devices.gmid_lut import GmIdLut
from ..devices.iv_table import IvTable
from ..models import SizingResult, TechParams, TransistorSizing, UnsupportedTechError
from ..opamp.embedded import EmbeddedOpamp, recognize_embedded_opamp, size_embedded_opamp
from ..opamp.models import SizingSpec
from .models import SAMPLE_HOLD_METRICS, SampleHoldSpec
from .tracking import TrackingCircuit

#: The share of the acquisition time given to the switch charging the hold
#: capacitor; the follower's own settling takes the rest.
SWITCH_SHARE = 0.25
#: The smallest hold capacitor, in F.  Under it the follower's own input
#: capacitance, which moves with the signal, is no longer small beside it.
HOLD_FLOOR_F = 0.5e-12
#: The gm/Id at which the table's gate-to-drain capacitance is read as the
#: overlap capacitance: a saturated device's is nothing else.
_OVERLAP_GM_ID = 10.0
#: The phase margin a two-stage follower is compensated for.  It has its
#: whole output fed back, the hardest case for an op-amp's stability.
FOLLOWER_PHASE_MARGIN_DEG = 60.0
#: The slot only a two-stage op-amp has.
SECOND_STAGE_SLOT = "second_stage"
#: The sampling switch's slot, and the hold capacitor's ref in the netlist.
SWITCH_SLOT, HOLD_REF = "sampling_switch", "c1_hold_capacitor"


def follower_bandwidth_hz(spec: SampleHoldSpec) -> float:
    """The bandwidth a follower needs to settle in its share of the
    acquisition time.

    A follower of bandwidth ``f`` closes on its input with the time constant
    ``1/(2π·f)``, and needs ``ln(step / settle_tol)`` of them to be within
    the tolerance.  Its share is what :data:`SWITCH_SHARE` leaves of the
    acquisition bound (of the track phase when there is no bound).

    :param spec: the sample-and-hold spec.
    :returns: the bandwidth in Hz.
    """
    budget_s = (1.0 - SWITCH_SHARE) * (spec.acquisition_time_max_s or spec.t_track)
    time_constants = math.log((spec.vin_max - spec.vin_min) / spec.settle_tol)
    return time_constants / (2.0 * math.pi * budget_s)


def opamp_spec(spec: SampleHoldSpec, two_stage: bool = False) -> SizingSpec:
    """The op-amp spec a sample-and-hold's follower is sized to.

    :param spec: the sample-and-hold spec.
    :param two_stage: the follower is a two-stage op-amp.
    :returns: an op-amp spec at the same supply, bias current and load, its
        input and its output resting at the middle of the input range.  For
        a one-stage op-amp it asks for no gain or speed: its speed follows
        its bias current, and what it reaches is read from the sized
        circuit.  A two-stage op-amp's compensation is planned for a
        bandwidth and a phase margin, so it is asked for
        :func:`follower_bandwidth_hz` and :data:`FOLLOWER_PHASE_MARGIN_DEG`.
    """
    base = SizingSpec(vdd=spec.vdd, vss=spec.vss, ibias=spec.ibias, cl=spec.cl,
                      vcm_v=spec.vin_mid, vout_level_v=spec.vin_mid)
    if not two_stage:
        return base
    return replace(base, gbw_min_hz=follower_bandwidth_hz(spec),
                   phase_margin_min_deg=FOLLOWER_PHASE_MARGIN_DEG)


class _Switch:
    """One technology's sampling-switch devices, read at an input voltage.

    A switch device's source is on the signal, so the gate drive it has left
    falls as the signal nears the rail its gate swings to, and its threshold
    rises with the distance between its source and its bulk.
    """

    def __init__(self, tech: TechParams, spec: SampleHoldSpec):
        """Read the tables.

        :param tech: the technology; it must have both tables.
        :param spec: the sample-and-hold spec.
        """
        self.tech, self.spec = tech, spec
        self.iv, self.lut = IvTable(tech.iv_table), GmIdLut(tech.gmid_lut)
        self.l_um = tech.length.snap(tech.length.min)

    def overdrive(self, dtype: str, vin: float) -> tuple[float, float]:
        """A closed switch device's threshold and gate overdrive.

        :param dtype: ``"nmos"`` or ``"pmos"``.
        :param vin: the signal's voltage in V.
        :returns: ``(threshold, gate drive above it)`` in V, the threshold
            raised by the body effect; the overdrive is 0 when the device
            does not conduct.
        """
        params, spec = mosfet_params(self.tech, dtype), self.spec
        drive, to_bulk = ((spec.vdd - vin, vin - spec.vss) if dtype == "nmos"
                          else (vin - spec.vss, spec.vdd - vin))
        vth = self.iv.vth(dtype, self.l_um) + body_vth_shift(params.gamma, params.phi, to_bulk)
        return vth, max(drive - vth, 0.0)

    def conductance_per_um(self, dtype: str, vin: float) -> float:
        """A closed switch device's conductance per µm of width.

        :param dtype: ``"nmos"`` or ``"pmos"``.
        :param vin: the signal's voltage in V.
        :returns: S/µm, from the I–V table at the gate drive the body effect
            leaves; 0 when the device does not conduct.
        """
        vth, overdrive = self.overdrive(dtype, vin)
        if overdrive <= 0.0:
            return 0.0
        return 1.0 / self.iv.r_on_w(dtype, self.l_um, self.iv.vth(dtype, self.l_um) + overdrive)

    def charge_per_um(self, dtype: str, vin: float) -> float:
        """The charge a switch device leaves on the hold node as it opens,
        per µm of width.

        Half of the charge in its channel, and what its gate's edge pushes
        through the overlap capacitance once the channel is gone.  An NMOS's
        gate falls and takes charge away; a PMOS's rises and adds it.

        :param dtype: ``"nmos"`` or ``"pmos"``.
        :param vin: the signal's voltage in V.
        :returns: C/µm, negative for an NMOS.
        """
        params, spec = mosfet_params(self.tech, dtype), self.spec
        vth, overdrive = self.overdrive(dtype, vin)
        caps = self.lut.gate_caps_per_w(dtype, _OVERLAP_GM_ID, self.l_um)
        overlap = caps[1] if caps is not None else 0.0
        # the gate's travel after the channel has gone: to its off rail
        travel = (vin - spec.vss if dtype == "nmos" else spec.vdd - vin) + vth
        charge = 0.5 * self.l_um * params.cox * overdrive + overlap * travel
        return -charge if dtype == "nmos" else charge


def switch_widths(switch: _Switch, devices: list[Device], hold_f: float) -> dict[str, float]:
    """The sampling switch's widths for a hold capacitor.

    The switch and the capacitor are a resistor and a capacitor in series:
    the capacitor closes on the input with their time constant, and needs
    ``ln(step / settle_tol)`` of them to be within the tolerance.  The
    switch is as wide as it takes for that to fit in :data:`SWITCH_SHARE` of
    the acquisition bound (of the track phase when there is no bound), at
    the input voltage where it conducts worst.  A transmission gate's PMOS
    is as much wider than its NMOS as it conducts worse mid-range, so the two
    share the work there.

    :param switch: the technology's switch devices.
    :param devices: the switch's transistors.
    :param hold_f: the hold capacitor in F.
    :returns: ref -> width in µm, on the grid, at least the narrowest device.
    """
    spec, tech = switch.spec, switch.tech
    mid = {d.ref: switch.conductance_per_um(d.type, spec.vin_mid) for d in devices}
    # each device's width as a multiple of the first's
    weight = {d.ref: (mid[devices[0].ref] / mid[d.ref] if mid[d.ref] > 0 else 1.0)
              for d in devices}
    per_um = min(sum(weight[d.ref] * switch.conductance_per_um(d.type, vin) for d in devices)
                 for vin in spec.levels)
    budget_s = SWITCH_SHARE * (spec.acquisition_time_max_s or spec.t_track)
    needed_s = hold_f * math.log((spec.vin_max - spec.vin_min) / spec.settle_tol) / budget_s
    first_um = needed_s / per_um if per_um > 0 else tech.width.max
    return {d.ref: max(tech.width.snap_total(first_um * weight[d.ref]), tech.width.min)
            for d in devices}


def pedestal(switch: _Switch, devices: list[Device], widths: dict[str, float],
             hold_f: float, vin: float) -> float:
    """The jump in the held voltage as the switch opens.

    :param switch: the technology's switch devices.
    :param devices: the switch's transistors.
    :param widths: ref -> width in µm.
    :param hold_f: the hold capacitor in F.
    :param vin: the signal's voltage in V.
    :returns: the jump in V: the devices' charges
        (:meth:`_Switch.charge_per_um`) over the capacitor.  A transmission
        gate's two partly cancel.
    """
    return sum(widths[d.ref] * switch.charge_per_um(d.type, vin) for d in devices) / hold_f


def worst_pedestal(switch: _Switch, devices: list[Device], widths: dict[str, float],
                   hold_f: float) -> float:
    """The largest pedestal over the input range, as a size.

    :param switch: the technology's switch devices.
    :param devices: the switch's transistors.
    :param widths: ref -> width in µm.
    :param hold_f: the hold capacitor in F.
    :returns: the largest :func:`pedestal` in V, without its sign.
    """
    return max(abs(pedestal(switch, devices, widths, hold_f, vin))
               for vin in switch.spec.levels)


def size_switch_and_capacitor(switch: _Switch,
                              devices: list[Device]) -> tuple[dict[str, float], float]:
    """Choose the switch's widths and the hold capacitor.

    The capacitor starts at :data:`HOLD_FLOOR_F`, with the switch as wide as
    the acquisition needs.  A switch that wide and a capacitor that size
    scale together: doubling both leaves the pedestal where it was.  A
    larger capacitor helps only when the switch is already at the narrowest
    device, and so wider than it needs to be.  So the capacitor is raised to
    what the pedestal bound asks only when the pedestal then meets it.

    :param switch: the technology's switch devices.
    :param devices: the switch's transistors.
    :returns: ``(ref -> width in µm, hold capacitor in F)``.
    """
    bound = switch.spec.pedestal_max_v
    hold_f = HOLD_FLOOR_F
    widths = switch_widths(switch, devices, hold_f)
    jump = worst_pedestal(switch, devices, widths, hold_f)
    if bound is not None and jump > bound:
        raised = hold_f * jump / bound
        raised_widths = switch_widths(switch, devices, raised)
        if worst_pedestal(switch, devices, raised_widths, raised) <= bound * (1.0 + 1e-9):
            return raised_widths, raised
    return widths, hold_f


def size_sample_hold(circuit: SynthesizedCircuit, tech: TechParams, spec: SampleHoldSpec, *,
                     opamp: EmbeddedOpamp | None = None) -> SizingResult:
    """Size a sample-and-hold circuit to a spec.

    :param circuit: a sample-and-hold circuit, as
        ``synthesize(circuit_type="sample_hold")`` builds it.
    :param tech: the technology; it must have a gm/Id table and an I–V table.
    :param spec: the sample-and-hold spec.
    :param opamp: the circuit's recognised op-amp
        (:func:`~circuitgenome.sizer.opamp.embedded.recognize_embedded_opamp`),
        when the caller already has it.
    :returns: every device's sizing, the hold capacitor, and the predicted
        metrics, keyed by :data:`~.models.SAMPLE_HOLD_METRICS`.  A follower
        that has not settled when the track phase ends has no acquisition
        time.  ``solver_status``, ``bias_feasible`` and the warnings are the
        op-amp sizer's; when it returns no sizes only the switch and the
        capacitor are sized and every metric is missing.
    :raises UnsupportedTechError: when ``tech`` has no gm/Id table or no I–V
        table.
    """
    if not (getattr(tech, "gmid_lut", None) and getattr(tech, "iv_table", None)):
        raise UnsupportedTechError(
            f"Sample-and-hold sizing needs a gm/Id table and an I–V table; technology "
            f"'{tech.name}' lacks one.")
    switch = _Switch(tech, spec)
    devices = [d for ref, d in circuit.devices if ref.endswith(f"_{SWITCH_SLOT}")]
    widths, hold_f = size_switch_and_capacitor(switch, devices)
    switches = {
        ref: TransistorSizing(ref=ref, w_um=w_um, l_um=switch.l_um, ids_a=0.0, vgs_v=spec.vdd,
                              vds_sat_v=0.0, fingers=math.ceil(w_um / tech.width.max - 1e-9))
        for ref, w_um in widths.items()}

    sized = size_embedded_opamp(opamp or recognize_embedded_opamp(circuit), tech,
                                opamp_spec(spec, SECOND_STAGE_SLOT in circuit.variant_map))
    warnings = [f"op-amp: {w}" for w in sized.warnings]
    capacitors = {**sized.capacitors, HOLD_REF: hold_f}
    if not sized.transistors:
        return replace(sized, transistors=switches, capacitors=capacitors, metrics={},
                       margins={}, warnings=warnings)
    transistors = {**sized.transistors, **switches}

    tracking = TrackingCircuit(circuit, transistors, sized.resistors, sized.capacitors,
                               hold_f, tech, spec)
    metrics = {
        "acquisition_time_s": tracking.acquisition_time(),
        "pedestal_v": worst_pedestal(switch, devices, widths, hold_f),
        "tracking_error_v": max(abs(tracking.tracking_error(vin)) for vin in spec.levels),
        "power_w": spec.vdd * tracking.supply_current(),
    }
    margins = {m.key: m.margin(metrics[m.key], spec) for m in SAMPLE_HOLD_METRICS
               if metrics[m.key] is not None and getattr(spec, m.spec_field) is not None}
    return SizingResult(
        transistors=transistors, resistors=dict(sized.resistors), capacitors=capacitors,
        metrics=metrics, margins=margins, solver_status=sized.solver_status,
        bias_feasible=sized.bias_feasible, warnings=warnings)
