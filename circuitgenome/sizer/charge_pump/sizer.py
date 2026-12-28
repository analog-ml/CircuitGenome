"""Size a charge pump: its current sources from the gm/Id table, its switches
from the I–V table.

:func:`size_charge_pump` takes a charge pump circuit and a
:class:`~.models.ChargePumpSpec`.

1. **The current sources.**  Every mirror device of one type is a multiple
   of one unit device, which carries the reference current ``ibias``.  The
   devices on the reference side are one unit; a branch's output device, and
   its cascode, are ``icp / ibias`` units.  The unit runs at the gm/Id the
   technology gives a current source, unless the output range leaves too
   little room: between the rail and the far end of the range a branch must
   fit its switch's drop and one saturation voltage per stacked device
   (:func:`unit_geometry`).
2. **The switches.**  Each is the shortest device, as wide as it takes to
   drop :data:`SWITCH_DROP_V` while it carries ``icp`` (:func:`switch_width`).
   A source-switched branch has a copy of its switch under the reference
   device; the two are kept in the ratio of their currents, so both drop the
   same (:func:`size_switches`).
3. **The bias generator's level devices** (a cascode's gate level, and the
   cascode inside the generator's own mirror chain) are tuned by the op-amp's
   pass for the same generator
   (:func:`~circuitgenome.sizer.opamp.gmid.size.bias_levels.tune_bias_levels`).

4. **The trim.**  A mirror's copy is not exact: the output device has more
   voltage across it than the reference device, and passes a few percent
   more.  The sized pump's currents are read with its switches held
   (:mod:`~circuitgenome.sizer.charge_pump.held_pump`), and each branch's
   output device is made narrower or wider by the ratio it missed ``icp``
   by, :data:`TRIM_ROUNDS` times.

The predicted metrics are the current error, the up/down mismatch and the
power, from the same reading.  The two pulse-charge metrics are not
predicted: they are measured in ngspice only.
"""
from __future__ import annotations

import math
from dataclasses import replace

from circuitgenome.synthesizer.models import Device, SynthesizedCircuit

from ..devices.device_model import CURRENT_SOURCE, sized_transistor
from ..devices.gmid_lut import GmIdLut
from ..devices.gmid_model import GeomResult, GmIdModel
from ..devices.iv_table import IvTable
from ..models import SizingResult, TechParams, TransistorSizing, UnsupportedTechError
from ..opamp.gmid.intent import intent_for_tech
from ..opamp.gmid.size.bias_levels import tune_bias_levels
from ..opamp.models import SizingSpec
from .held_pump import (
    HeldPump,
    at_mid_range,
    current_error,
    current_mismatch,
    current_readings,
)
from .models import CHARGE_PUMP_METRICS, ChargePumpSpec

#: What a switch drops while it carries the pump current, in V.  Less makes
#: the switch wider, and a wider switch moves more charge each time it turns.
SWITCH_DROP_V = 0.05
#: Room left over in a branch's headroom after the switch's drop and the
#: stacked devices' saturation voltages, in V.
HEADROOM_MARGIN_V = 0.05
#: The narrowest copy of a switch, in µm.  The tables hold one current per µm
#: of width, which a much narrower device does not follow; with the copy at
#: its smallest width the down current read 5 % off in ngspice.
COPY_MIN_W_UM = 1.0
#: How many times each branch's output device is re-sized by the ratio its
#: predicted current missed ``icp`` by.
TRIM_ROUNDS = 2
#: The slots of a pump's two branches: the current source, its switch, the
#: type of their transistors, and the branch's current in a reading
#: (:func:`~.held_pump.current_readings`).
BRANCHES = (("up_source", "up_switch", "pmos", "up_a"),
            ("down_sink", "down_switch", "nmos", "down_a"))
BIAS_SLOT = "bias_gen"


def slot_devices(circuit: SynthesizedCircuit) -> dict[str, list[Device]]:
    """A circuit's devices by the slot they belong to.

    :param circuit: the circuit.
    :returns: slot name -> its devices, in netlist order.
    """
    return {slot: [d for ref, d in circuit.devices if ref.endswith(f"_{slot}")]
            for slot in circuit.variant_map}


def source_roles(devices: list[Device]) -> dict[str, Device | None]:
    """The devices of one current source, by what each does.

    :param devices: the MOSFETs of an ``up_source`` or ``down_sink`` slot.
    :returns: ``reference`` (the diode-connected device), ``output`` (the
        device mirroring it), ``cascode`` (the device above the output
        device, or ``None``) and ``copy`` (the always-on copy of the switch
        under the reference device, or ``None``).
    """
    reference = next(d for d in devices if d.terminals["d"] == d.terminals["g"])
    output = next(d for d in devices
                  if d.terminals["g"] == reference.terminals["g"] and d is not reference)
    return {"reference": reference, "output": output,
            "cascode": next((d for d in devices if d.terminals["s"] == output.terminals["d"]),
                            None),
            "copy": next((d for d in devices if d.terminals["d"] == reference.terminals["s"]),
                         None)}


def unit_geometry(model: GmIdModel, dtype: str, ibias: float, headroom_v: float,
                  stacked: int) -> GeomResult | None:
    """The unit device of one type: a current-source device carrying ``ibias``.

    :param model: the technology's gm/Id model.
    :param dtype: ``"nmos"`` or ``"pmos"``.
    :param ibias: the reference current in A.
    :param headroom_v: the room between the branch's rail and the far end of
        the output range, in V.
    :param stacked: how many saturated devices the branch stacks in it: 1 for
        a mirror, 2 with a cascode.
    :returns: the unit's width, length and gm/Id, with the gm/Id raised
        above the policy's when the devices' saturation voltages would not
        fit otherwise; ``None`` when no gm/Id on the table fits.
    """
    budget_v = (headroom_v - SWITCH_DROP_V - HEADROOM_MARGIN_V) / stacked
    fitting = model.lut.min_gm_id_for_vdsat(dtype, model.role_length(CURRENT_SOURCE), budget_v)
    if fitting is None:
        return None
    return model.geometry_for(dtype, ibias, CURRENT_SOURCE, gm_id_min=fitting)


def switch_width(iv: IvTable, dtype: str, l_um: float, vdd: float, ids_a: float) -> float:
    """The width at which a switch drops :data:`SWITCH_DROP_V`.

    :param iv: the technology's I–V table.
    :param dtype: ``"nmos"`` or ``"pmos"``.
    :param l_um: the switch's length in µm.
    :param vdd: the supply in V, the switch's gate drive while on.
    :param ids_a: the current it carries, in A.
    :returns: the width in µm.
    """
    return ids_a / iv.id_per_w(dtype, l_um, vdd, SWITCH_DROP_V)


class _Builder:
    """The sizing records of one pump, as its devices are sized."""

    def __init__(self, model: GmIdModel, tech: TechParams, spec: ChargePumpSpec):
        """Start with no device sized.

        :param model: the technology's gm/Id model.
        :param tech: the technology, for the width grid.
        :param spec: the charge pump spec.
        """
        self.model, self.tech, self.spec = model, tech, spec
        self.sizing: dict[str, TransistorSizing] = {}

    def _on_grid(self, w_um: float) -> float:
        """A width on the technology's grid, at least its narrowest device.

        :param w_um: the width wanted, in µm.
        :returns: the width on the grid, in µm.
        """
        return max(self.tech.width.snap_total(w_um), self.tech.width.min)

    def mirror(self, device: Device, unit: GeomResult, units: float, ids_a: float) -> None:
        """Size a mirror device as a multiple of its type's unit.

        :param device: the device.
        :param unit: the unit device of its type (:func:`unit_geometry`).
        :param units: how many units wide it is.
        :param ids_a: the current it carries, in A.
        """
        self.sizing[device.ref] = sized_transistor(
            self.model, device.ref, device.type, self._on_grid(unit.w_um * units),
            unit.l_um, ids_a)

    def switch(self, device: Device, w_um: float, l_um: float, ids_a: float) -> float:
        """Size a switch, or a switch's copy.

        Its record holds the gate drive it has while on and the drop it was
        sized for, where a saturated device holds its ``Vgs`` and ``Vdsat``.

        :param device: the device.
        :param w_um: its width in µm, before the grid.
        :param l_um: its length in µm.
        :param ids_a: the current it carries while on, in A.
        :returns: the width it was given, in µm.
        """
        w_um = self._on_grid(w_um)
        self.sizing[device.ref] = TransistorSizing(
            ref=device.ref, w_um=w_um, l_um=l_um, ids_a=ids_a, vgs_v=self.spec.vdd,
            vds_sat_v=SWITCH_DROP_V)
        return w_um


def size_switches(builder: _Builder, iv: IvTable, switch: Device, copy: Device | None) -> None:
    """Size one branch's switch, and its copy when the branch has one.

    The copy carries ``ibias`` where the switch carries ``icp``.  It is that
    many times narrower, so both drop the same, and never narrower than
    :data:`COPY_MIN_W_UM`: the switch is widened to keep the ratio.

    :param builder: the pump's sizing so far; the two records are added.
    :param iv: the technology's I–V table.
    :param switch: the branch's switch.
    :param copy: the copy of it under the reference device, or ``None``.
    """
    spec, tech = builder.spec, builder.tech
    l_um = tech.length.snap(tech.length.min)
    w_um = switch_width(iv, switch.type, l_um, spec.vdd, spec.icp)
    if copy is not None:
        ratio = spec.icp / spec.ibias
        w_um = ratio * builder.switch(copy, max(w_um / ratio, COPY_MIN_W_UM), l_um, spec.ibias)
    builder.switch(switch, w_um, l_um, spec.icp)


def _unsized(warning: str) -> SizingResult:
    """The result of a pump that cannot be sized.

    :param warning: why.
    :returns: a result with no sizes and no metrics.
    """
    return SizingResult(transistors={}, resistors={}, capacitors={}, metrics={}, margins={},
                        solver_status="GMID", bias_feasible=False, warnings=[warning])


def size_charge_pump(circuit: SynthesizedCircuit, tech: TechParams,
                     spec: ChargePumpSpec) -> SizingResult:
    """Size a charge pump circuit to a spec.

    :param circuit: a charge pump circuit, as
        ``synthesize(circuit_type="charge_pump")`` builds it.
    :param tech: the technology; it must have a gm/Id table and an I–V table.
    :param spec: the charge pump spec.
    :returns: every device's sizing, the bias generator's level resistors,
        and the predicted current error, up/down mismatch and power, keyed as
        :data:`~.models.CHARGE_PUMP_METRICS` lists them.  The two pulse-charge
        metrics are not predicted.  With an output range that leaves a branch
        too little room, no device is sized and a warning says which branch.
    :raises UnsupportedTechError: when ``tech`` has no gm/Id table or no I–V
        table.
    """
    if not (getattr(tech, "gmid_lut", None) and getattr(tech, "iv_table", None)):
        raise UnsupportedTechError(
            f"Charge pump sizing needs a gm/Id table and an I–V table; technology "
            f"'{tech.name}' lacks one.")
    model = GmIdModel(tech, GmIdLut(tech.gmid_lut), intent_for_tech(tech.name).role_policy())
    iv = IvTable(tech.iv_table)
    by_slot = slot_devices(circuit)
    mosfets = {slot: [d for d in devices if d.type in ("nmos", "pmos")]
               for slot, devices in by_slot.items()}
    roles = {source: source_roles(mosfets[source]) for source, *_ in BRANCHES}
    headroom = {"pmos": spec.vdd - spec.vout_max, "nmos": spec.vout_min - spec.vss}

    units: dict[str, GeomResult] = {}
    for source, _, dtype, _ in BRANCHES:
        stacked = 2 if roles[source]["cascode"] is not None else 1
        unit = unit_geometry(model, dtype, spec.ibias, headroom[dtype], stacked)
        if unit is None:
            return _unsized(
                f"{source}: {headroom[dtype]:.2f} V between the rail and the output range "
                f"does not fit {stacked} saturated device(s) and the switch")
        units[dtype] = unit

    builder = _Builder(model, tech, spec)
    #: How many units wide each branch's output device is; the trim moves it.
    multiple = {source: spec.icp / spec.ibias for source, *_ in BRANCHES}

    def size_outputs(source: str, dtype: str) -> list[str]:
        """Size a branch's output device and its cascode at the branch's
        present multiple; returns their refs.

        :param source: the branch's current-source slot, ``"up_source"`` or
            ``"down_sink"``.
        :param dtype: the type of its transistors, ``"nmos"`` or ``"pmos"``.
        :returns: the refs of the devices sized: the output device, then the
            cascode when the branch has one.
        """
        devices = [d for d in (roles[source]["output"], roles[source]["cascode"])
                   if d is not None]
        for device in devices:
            builder.mirror(device, units[dtype], multiple[source], spec.icp)
        return [d.ref for d in devices]

    for device in mosfets[BIAS_SLOT]:
        builder.mirror(device, units[device.type], 1.0, spec.ibias)
    for source, switch_slot, dtype, _ in BRANCHES:
        builder.mirror(roles[source]["reference"], units[dtype], 1.0, spec.ibias)
        size_outputs(source, dtype)
        size_switches(builder, iv, mosfets[switch_slot][0], roles[source]["copy"])

    resistors = {slot: [d for d in devices if d.type == "resistor"]
                 for slot, devices in by_slot.items()}
    transistors, level_resistors, warnings, feasible = tune_bias_levels(
        mosfets, resistors, {ref: s.ids_a for ref, s in builder.sizing.items()},
        builder.sizing, model,
        SizingSpec(vdd=spec.vdd, vss=spec.vss, ibias=spec.ibias, cl=0.0), tech)

    def read() -> dict:
        """The sized pump's currents, wide devices counted in fingers.

        :returns: ``up_a`` and ``down_a``, the up and the down current in A
            over the output range, and ``supply_a``, the supply current in A
            at rest (:func:`~.held_pump.current_readings`).
        """
        for ref, s in transistors.items():
            transistors[ref] = replace(s, fingers=max(
                s.fingers, math.ceil(s.w_um / tech.width.max - 1e-9)))
        return current_readings(HeldPump(circuit, transistors, level_resistors, tech, spec))

    readings = read()
    for _ in range(TRIM_ROUNDS):
        for source, _, dtype, current in BRANCHES:
            multiple[source] *= spec.icp / at_mid_range(readings[current])
            for ref in size_outputs(source, dtype):
                transistors[ref] = builder.sizing[ref]
        readings = read()

    metrics = {
        "current_error": current_error(readings["up_a"], readings["down_a"], spec.icp),
        "current_mismatch": current_mismatch(readings["up_a"], readings["down_a"], spec.icp),
        "power_w": spec.vdd * readings["supply_a"],
    }
    margins = {m.key: m.margin(metrics[m.key], spec) for m in CHARGE_PUMP_METRICS
               if m.key in metrics and getattr(spec, m.spec_field) is not None}
    return SizingResult(
        transistors=transistors, resistors=level_resistors, capacitors={}, metrics=metrics,
        margins=margins, solver_status="GMID", bias_feasible=feasible, warnings=warnings)
