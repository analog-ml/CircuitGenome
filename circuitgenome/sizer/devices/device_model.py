"""Small-signal device-model abstraction shared by both sizing paths.

The op-amp *topology* relationships (gain = ∏ gmᵢ·routᵢ, GBW = gm1/2πCc, phase
margin, CMRR, …) are model-independent — only the device *primitives* differ:

* the **square law** (:class:`~.square_law_model.SquareLawModel`), used for a
  technology with no gm/Id table (the built-in generic one), and
* the **gm/Id** lookup table (:class:`~.gmid_model.GmIdModel`), used for every
  technology that ships one (PTM45, GF180MCU, SKY130).

Both implement :class:`DeviceModel`, so the code that takes a model
(:func:`~.requirements.compute_requirements`,
:func:`~.stage_chain.build_stage_chain`) is written once for both paths.

Three roles drive the gm/Id policy:

* ``"signal"`` — a gain/transconductance device (input pair, gain-stage signal
  transistor): its gm/Id is set by the required gm; L favours a balance of gain
  and ft.
* ``"current_source"`` — a bias/load device (tail, current-source load, bias
  gen): no gm target; sized at a nominal gm/Id and a longer L for high output
  resistance.
* ``"cascode"`` — a cascode device: no gm target; sized at its own nominal
  gm/Id and a length between the other two.

Three formulas need only the geometry and a process constant, so both backends
compute them the same way and they are kept here: :func:`cgs`, :func:`cdb` and
:func:`body_vth_shift`.
"""
from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from circuitgenome.synthesizer.models import Device

from ..models import MosfetParams, TechParams, TransistorSizing

SIGNAL = "signal"
CURRENT_SOURCE = "current_source"
CASCODE = "cascode"


class DeviceModel(Protocol):
    """Small-signal primitives consumed by requirement-derivation and metrics.

    All geometry arguments are in µm and currents in A; ``dtype`` is ``"nmos"``
    or ``"pmos"``.  :class:`~.square_law_model.SquareLawModel` implements these
    from the square law and :class:`~.gmid_model.GmIdModel` from the LUT, so the
    topology math in :mod:`.requirements` and :mod:`.stage_chain` can call
    through one interface.
    """

    def gm(self, dtype: str, w_um: float, l_um: float, ids: float) -> float:
        """Transconductance gm in A/V at the device's operating point.

        :param dtype: ``"nmos"`` or ``"pmos"``.
        :param w_um: gate width in µm.
        :param l_um: gate length in µm.
        :param ids: drain current in A.
        :returns: gm in A/V.
        """
        ...

    def gds(self, dtype: str, w_um: float, l_um: float, ids: float,
            vds: float | None = None) -> float:
        """Output conductance gds in A/V at the device's operating point.

        ``vds`` is the device's quiescent ``|Vds|`` in V when known; ``None``
        keeps the backend's single-point value.

        :param dtype: ``"nmos"`` or ``"pmos"``.
        :param w_um: gate width in µm.
        :param l_um: gate length in µm.
        :param ids: drain current in A.
        :param vds: the device's quiescent ``|Vds|`` in V, or ``None``.
        :returns: gds in A/V.
        """
        ...

    def gmb(self, dtype: str, w_um: float, l_um: float, ids: float,
            vsb: float) -> float:
        """Body transconductance gmbs in A/V at reverse body bias ``vsb`` (V).

        A cascode whose source swings against a fixed bulk adds it to its
        ``gm`` in the ``ro·(1 + gm·R)`` boost.

        :param dtype: ``"nmos"`` or ``"pmos"``.
        :param w_um: gate width in µm.
        :param l_um: gate length in µm.
        :param ids: drain current in A.
        :param vsb: source-to-bulk reverse bias in V.
        :returns: gmbs in A/V.
        """
        ...

    def vds_sat(self, dtype: str, w_um: float, l_um: float, ids: float) -> float:
        """Minimum \\|VDS\\| for saturation in V.

        :param dtype: ``"nmos"`` or ``"pmos"``.
        :param w_um: gate width in µm.
        :param l_um: gate length in µm.
        :param ids: drain current in A.
        :returns: the saturation voltage in V.
        """
        ...

    def cgs(self, dtype: str, w_um: float, l_um: float) -> float:
        """Gate-source capacitance in F, or ``0.0`` when the tech has no ``cox``.

        Bias-independent in both backends: it comes from the geometry and the
        process ``Cox`` alone (see :func:`~.device_model.cgs`), which is why it
        takes no current.

        :param dtype: ``"nmos"`` or ``"pmos"``.
        :param w_um: gate width in µm.
        :param l_um: gate length in µm.
        :returns: the capacitance in F.
        """
        ...

    def cgg(self, dtype: str, w_um: float, l_um: float, ids: float) -> float:
        """Total gate capacitance in F at the device's operating point.

        Unlike :meth:`cgs` it follows the inversion level: a wide device in
        weak inversion has a fraction of ``(2/3)·W·L·Cox`` on its gate (a
        100 µm PTM45 device at gm/Id 24: 34 fF, not 166 fF; issue #274).

        :param dtype: ``"nmos"`` or ``"pmos"``.
        :param w_um: gate width in µm.
        :param l_um: gate length in µm.
        :param ids: drain current in A.
        :returns: the capacitance in F.
        """
        ...

    def gate_caps(self, dtype: str, w_um: float, l_um: float,
                  ids: float) -> tuple[float, float]:
        """The gate's capacitance to the source and to the drain in F, as a
        small signal sees them: ``(Cgs, Cgd)``, overlaps included where the
        backend measures them.

        :param dtype: ``"nmos"`` or ``"pmos"``.
        :param w_um: gate width in µm.
        :param l_um: gate length in µm.
        :param ids: drain current in A.
        :returns: ``(Cgs, Cgd)`` in F.
        """
        ...

    def cdb(self, dtype: str, w_um: float) -> float:
        """Drain junction capacitance in F, or ``0.0`` when the tech has no
        ``cdb`` (see :func:`~.device_model.cdb`).

        :param dtype: ``"nmos"`` or ``"pmos"``.
        :param w_um: gate width in µm.
        :returns: the capacitance in F.
        """
        ...

    def vgs(self, dtype: str, w_um: float, l_um: float, ids: float) -> float:
        """Gate-source voltage in V (signed: +ve NMOS, −ve PMOS).

        :param dtype: ``"nmos"`` or ``"pmos"``.
        :param w_um: gate width in µm.
        :param l_um: gate length in µm.
        :param ids: drain current in A.
        :returns: ``Vgs`` in V.
        """
        ...

    def body_vth_shift(self, dtype: str, vsb: float) -> float:
        """Threshold rise in V at source-bulk reverse bias ``vsb`` (body effect).

        Neither backend's ``vgs`` carries it (the LUT is characterised at
        ``Vsb = 0``); ``0.0`` when the tech supplies no ``gamma``.

        :param dtype: ``"nmos"`` or ``"pmos"``.
        :param vsb: source-to-bulk reverse bias in V.
        :returns: the threshold rise in V.
        """
        ...

    def gm_ceiling(self, dtype: str, ids: float, l_um: float) -> float:
        """Physical upper bound on gm in A/V (weak-inversion limit).

        :param dtype: ``"nmos"`` or ``"pmos"``.
        :param ids: drain current in A.
        :param l_um: gate length in µm.
        :returns: the most gm the device can reach at that current, in A/V.
        """
        ...

    def gds_estimate(self, dtype: str, ids: float, role: str) -> float:
        """Geometry-free gds in A/V from the device's ``role``.

        Used during requirement derivation, before geometry is chosen, where
        the square law returns ``λ·Id`` and gm/Id uses the role's nominal operating
        point (see :data:`SIGNAL` / :data:`CURRENT_SOURCE` / :data:`CASCODE`).

        :param dtype: ``"nmos"`` or ``"pmos"``.
        :param ids: drain current in A.
        :param role: the device's role: ``"signal"``, ``"current_source"``
            or ``"cascode"``.
        :returns: gds in A/V.
        """
        ...

    def realized_gm(self, dtype: str, gm_req: float, ids: float) -> float:
        """The gm in A/V that geometry will actually deliver for ``gm_req``.

        A requirement derived from one stage feeds the next one's requirement
        (PM needs the gm1 the input pair will really have, not the gm1 that was
        asked for).  Where the geometry step rounds up to a discrete grid or
        floors the operating point, the delivered gm overshoots the request and
        the model says so; otherwise ``gm_req`` comes back unchanged.

        :param dtype: ``"nmos"`` or ``"pmos"``.
        :param gm_req: the transconductance asked for, in A/V.
        :param ids: drain current in A.
        :returns: the gm the geometry will deliver, in A/V.
        """
        ...

    def width_for_gm(self, dtype: str, gm: float, ids: float, l_um: float) -> float:
        """The gate width in µm at which a device reaches ``gm`` (A/V) at
        drain current ``ids`` (A) and length ``l_um`` (µm).

        The inverse of :meth:`gm`.  The width is neither snapped to the grid
        nor kept inside the technology's range.

        :param dtype: ``"nmos"`` or ``"pmos"``.
        :param gm: the transconductance to reach, in A/V.
        :param ids: drain current in A.
        :param l_um: gate length in µm.
        :returns: the gate width in µm.
        """
        ...


def mosfet_params(tech: TechParams, dtype: str) -> MosfetParams:
    """Return the :class:`~.models.MosfetParams` for ``dtype`` (nmos/pmos).

    :param tech: the technology.
    :param dtype: ``"nmos"`` or ``"pmos"``.
    :returns: that device type's parameters.
    """
    return tech.nmos if dtype == "nmos" else tech.pmos


def clamped_gm(model: DeviceModel, dtype: str, s: TransistorSizing) -> float:
    """The gm of a sized device, capped at the weak-inversion ceiling.

    :param model: the device model.
    :param dtype: ``"nmos"`` or ``"pmos"``.
    :param s: the device's sizing, read for its width, length and current.
    :returns: gm in A/V.
    """
    return min(model.gm(dtype, s.w_um, s.l_um, s.ids_a),
               model.gm_ceiling(dtype, s.ids_a, s.l_um))


def widest_gm(model: DeviceModel, dtype: str, s: TransistorSizing) -> float:
    """The most gm a device can reach at its length and current.

    :param model: the device model; its ``tech`` sets the widest single device.
    :param dtype: ``"nmos"`` or ``"pmos"``.
    :param s: the device's sizing, read for its length and current.
    :returns: gm in A/V at the widest single PDK device, capped at the
        weak-inversion ceiling.
    """
    return min(model.gm(dtype, model.tech.width.max, s.l_um, s.ids_a),
               model.gm_ceiling(dtype, s.ids_a, s.l_um))


@dataclass(frozen=True)
class SizedDevice:
    """One transistor at its solved size, read through a device model.

    A model's primitives take a type, a width, a length and a current.  This
    record holds what a caller already has -- the model, the device and its
    sizing -- and passes those on, so no call site spells the argument list
    out.  The device's ``Vgs`` and ``Vdsat`` need no read: its sizing carries
    them (``sizing.vgs_v``, ``sizing.vds_sat_v``).

    :param model: the device model.
    :param device: the transistor.
    :param sizing: its solved sizing.
    """
    model: DeviceModel
    device: Device
    sizing: TransistorSizing

    @property
    def gm(self) -> float:
        """Transconductance in A/V.

        :returns: gm in A/V, read from the model at the device's size.
        """
        s = self.sizing
        return self.model.gm(self.device.type, s.w_um, s.l_um, s.ids_a)

    def gds(self, vds: float | None = None) -> float:
        """Output conductance in A/V.

        :param vds: the device's quiescent ``|Vds|`` in V when known; ``None``
            keeps the model's single-point value.
        :returns: gds in A/V.
        """
        s = self.sizing
        return self.model.gds(self.device.type, s.w_um, s.l_um, s.ids_a, vds=vds)

    def gmb(self, vsb: float) -> float:
        """Body transconductance in A/V at source-to-bulk voltage ``vsb`` (V).

        :param vsb: source-to-bulk reverse bias in V.
        :returns: gmbs in A/V.
        """
        s = self.sizing
        return self.model.gmb(self.device.type, s.w_um, s.l_um, s.ids_a, vsb)

    @property
    def cgs(self) -> float:
        """Gate-source capacitance in F.

        :returns: the capacitance in F, or ``0.0`` when the tech has no
            ``cox``.
        """
        return self.model.cgs(self.device.type, self.sizing.w_um, self.sizing.l_um)

    @property
    def gate_caps(self) -> tuple[float, float]:
        """The gate's capacitance in F to the source and to the drain, as a
        small signal sees them, overlaps included
        (:meth:`DeviceModel.gate_caps`).

        :returns: ``(Cgs, Cgd)`` in F.
        """
        s = self.sizing
        return self.model.gate_caps(self.device.type, s.w_um, s.l_um, s.ids_a)

    @property
    def cdb(self) -> float:
        """Drain-bulk junction capacitance in F.

        :returns: the capacitance in F, or ``0.0`` when the tech has no
            ``cdb``.
        """
        return self.model.cdb(self.device.type, self.sizing.w_um)


def sized(model: DeviceModel, sizing: dict[str, TransistorSizing],
          device: Device) -> SizedDevice | None:
    """``device`` with its sizing, ready to read.

    :param model: the device model.
    :param sizing: ref -> the device's sizing.
    :param device: the transistor to look up.
    :returns: the :class:`SizedDevice`, or ``None`` when ``device`` has no
        sizing.
    """
    s = sizing.get(device.ref)
    return SizedDevice(model, device, s) if s is not None else None


def node_cap_at(model: DeviceModel, dtype: str, s: TransistorSizing,
                c_node: float, gate_cap: Callable[[float], float],
                *, capped: bool = True) -> Callable[[float], float]:
    """The capacitance on a node, as a function of the gm one device gated
    there is re-sized for.

    Re-sizing the device for another gm, at its own current and length,
    swaps its gate capacitance for the new one; the rest of the node stays.

    :param model: the device model; its ``tech`` gives the width range.
    :param dtype: the device's type, ``"nmos"`` or ``"pmos"``.
    :param s: the device's sizing as it stands.
    :param c_node: the node's capacitance in F at that sizing.
    :param gate_cap: the device's gate capacitance in F at a width in µm: the
        same reading ``c_node`` was built from (``cgs``, or ``Cgs`` of
        :meth:`DeviceModel.gate_caps`).
    :param capped: keep the width at or under the widest single device;
        ``False`` for a device the geometry builds from parallel fingers.
    :returns: a function from gm in A/V to the node's capacitance in F.
    """
    width = model.tech.width
    c_now = gate_cap(s.w_um)

    def at(gm: float) -> float:
        """The node's capacitance with the device re-sized for ``gm``.

        :param gm: the transconductance to re-size the device for, in A/V.
        :returns: the node's capacitance in F.
        """
        w_um = max(model.width_for_gm(dtype, gm, s.ids_a, s.l_um), width.min)
        if capped:
            w_um = min(w_um, width.max)
        return c_node - c_now + gate_cap(w_um)
    return at


def sized_transistor(model: DeviceModel, ref: str, dtype: str, w_um: float,
                     l_um: float, ids_a: float) -> TransistorSizing:
    """One device's sizing record, with its ``Vgs`` and ``Vdsat`` read from
    the model at that size.

    :param model: the device model.
    :param ref: the device's reference in the netlist.
    :param dtype: ``"nmos"`` or ``"pmos"``.
    :param w_um: gate width in µm.
    :param l_um: gate length in µm.
    :param ids_a: quiescent drain current in A.
    :returns: the sizing, as one device (``fingers`` is 1).
    """
    return TransistorSizing(
        ref=ref, w_um=w_um, l_um=l_um, ids_a=ids_a,
        vgs_v=model.vgs(dtype, w_um, l_um, ids_a),
        vds_sat_v=model.vds_sat(dtype, w_um, l_um, ids_a))


# ---------------------------------------------------------------------------
# Formulas both backends share
# ---------------------------------------------------------------------------

# Share of the full gate-oxide capacitance W·L·Cox that appears as Cgs in
# saturation (the channel pinches off at the drain): the long-channel 2/3.
_CGS_SAT_FRACTION = 2.0 / 3.0


def cgs(cox_f_per_um2: float | None, w_um: float, l_um: float) -> float:
    """Gate-source capacitance in F, in saturation.

    Cgs = (2/3)·W·L·Cox

    Overlap and fringe capacitance are ignored, so this reads low at short L.

    :param cox_f_per_um2: Gate-oxide capacitance per area in F/µm², or
        ``None`` when the tech gives none.
    :param w_um: Gate width in µm.
    :param l_um: Gate length in µm.
    :returns: ``0.0`` without ``cox_f_per_um2``: the caller's signal that no
        pole can be placed.
    """
    if not cox_f_per_um2:
        return 0.0
    return _CGS_SAT_FRACTION * w_um * l_um * cox_f_per_um2


def cdb(cdb_f_per_um: float | None, w_um: float) -> float:
    """Drain-bulk junction capacitance in F.

    Cdb = W·cdb

    The drain's area grows with the width, not the length.  It matters
    where a node carries little else: behind an output buffer the third
    stage's drains are most of what its output node carries (#266), and so
    are the drains on a comparator's or a ring oscillator's internal nodes.

    :param cdb_f_per_um: Junction capacitance per µm of width in F/µm, or
        ``None`` when the tech gives none (returns ``0.0``).
    :param w_um: The device's total gate width in µm.
    :returns: The capacitance in F.
    """
    return (cdb_f_per_um or 0.0) * w_um


def body_vth_shift(gamma: float, two_phi: float, vsb: float) -> float:
    r"""Threshold-voltage rise in V when the source sits above the bulk
    (body effect).

    ΔVth = γ·(√(2φF + Vsb) − √(2φF))

    :param gamma: Body-effect coefficient γ in √V (``0`` gives no shift).
    :param two_phi: Surface potential 2φF in V.
    :param vsb: Source-to-bulk voltage \|Vsb\| in V; negative (forward bias)
        counts as ``0``.
    :returns: Always ≥ 0.
    """
    if gamma <= 0.0:
        return 0.0
    return gamma * (math.sqrt(two_phi + max(vsb, 0.0)) - math.sqrt(two_phi))
