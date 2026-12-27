"""The gm/Id backend: :class:`GmIdModel` reads a measured lookup table
(:class:`~.gmid_lut.GmIdLut`) behind :class:`~.device_model.DeviceModel`.

Used for every technology that ships a table (PTM45, GF180MCU, SKY130).
Besides the primitives every backend provides, it does the reverse lookup the
procedural geometry pass needs -- from a current and a gm target to a width
(:meth:`GmIdModel.geometry_for`) -- with the channel length and the nominal
gm/Id of each device role set by a :class:`GmIdPolicy`.
"""
from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass

from ..models import TechParams, TransistorSizing
from .device_model import (
    CASCODE,
    CURRENT_SOURCE,
    SIGNAL,
    body_vth_shift,
    cdb,
    cgs,
    mosfet_params,
    sized_transistor,
)
from .gmid_lut import GmIdLut


@dataclass
class GmIdPolicy:
    """L / gm-Id selection policy for the procedural gm/Id sizer.

    One L and gm/Id per device role, used where the model knows a device's role
    but not its own choice.  It has no defaults: the gm/Id sizer builds it from
    its design-intent registry
    (:meth:`~circuitgenome.sizer.opamp.gmid.intent.GmIdIntent.role_policy`), which
    keeps each value and the reason for it.
    """
    signal_l_mult: float        # signal-device L as a multiple of L_min
    cs_l_mult: float            # current-source L as a multiple of L_min
    cascode_l_mult: float       # cascode-device L as a multiple of L_min
    signal_nominal_gmid: float  # gm/Id used for pre-geometry gds estimate
    cs_gmid: float              # nominal current-source gm/Id (1/V)
    cascode_gmid: float         # cascode gm/Id (strong inversion → small Vdsat)


@dataclass
class GeomResult:
    """Geometry computed for one device by :meth:`GmIdModel.geometry_for`.

    :param w_um: Gate width in µm.
    :param l_um: Gate length in µm (from the L-policy, grid-snapped).
    :param gm_id: Operating transconductance efficiency gm/Id in 1/V.
    :param gm_id_capped: ``True`` when the gm/Id target was clamped to the
        table's weak-inversion ceiling (the design will fall short of its gm).
    """
    w_um: float
    l_um: float
    gm_id: float
    gm_id_capped: bool


class GmIdModel:
    """LUT-backed primitives + geometry inversion and L-policy."""

    def __init__(self, tech: TechParams, lut: GmIdLut, policy: GmIdPolicy):
        """Bind a tech, its gm/Id table and an L-policy.

        :param tech: the technology.
        :param lut: the technology's gm/Id table.
        :param policy: the L and gm/Id per device role (:class:`GmIdPolicy`).
        """
        self.tech = tech
        self.lut = lut
        self.policy = policy

    # -- geometry / grid helpers -------------------------------------------
    def role_length(self, role: str) -> float:
        """Channel length for ``role`` from the L-policy multiplier (µm, snapped).

        :param role: the device's role: ``"current_source"`` or ``"cascode"``;
            anything else reads as ``"signal"``.
        :returns: the channel length in µm, on the technology's length grid.
        """
        mult = {CURRENT_SOURCE: self.policy.cs_l_mult,
                CASCODE: self.policy.cascode_l_mult}.get(role, self.policy.signal_l_mult)
        return self.length_for(mult)

    def length_for(self, l_mult: float) -> float:
        """Channel length for an explicit L multiple of ``length.min`` (µm, snapped).

        :param l_mult: the length as a multiple of the technology's shortest
            channel (no unit).
        :returns: the channel length in µm, on the technology's length grid.
        """
        return self.tech.length.snap(l_mult * self.tech.length.min)

    def _role_gm_id(self, role: str) -> float:
        """Nominal gm/Id for a non-signal role (current source / cascode).

        :param role: the device's role: ``"cascode"``; anything else reads as
            ``"current_source"``.
        :returns: the policy's gm/Id for that role, in 1/V.
        """
        return (self.policy.cascode_gmid if role == CASCODE
                else self.policy.cs_gmid)

    def _gm_id_at(self, dtype: str, w_um: float, l_um: float, ids: float) -> float:
        """Recover the operating gm/Id from a solved (W, L, Id) via the LUT inverse.

        :param dtype: ``"nmos"`` or ``"pmos"``.
        :param w_um: gate width in µm.
        :param l_um: gate length in µm.
        :param ids: drain current in A (sign ignored).
        :returns: the gm/Id in 1/V; the policy's current-source value for a
            device with no width.
        """
        if w_um <= 0:
            return self.policy.cs_gmid
        return self.lut.gm_id_from_idw(dtype, abs(ids) / w_um, l_um)

    # -- DeviceModel primitives (geometry known) ---------------------------
    def gm(self, dtype, w_um, l_um, ids):
        """Transconductance ``(gm/Id)·|Id|`` at the geometry's operating point.

        :param dtype: ``"nmos"`` or ``"pmos"``.
        :param w_um: gate width in µm.
        :param l_um: gate length in µm.
        :param ids: drain current in A (sign ignored).
        :returns: gm in A/V.
        """
        return self._gm_id_at(dtype, w_um, l_um, ids) * abs(ids)

    def gds(self, dtype, w_um, l_um, ids, vds=None):
        """Output conductance ``gm/(gm/gds)`` read from the LUT at the operating gm/Id.

        The table holds gds at ``Vds = Vdd/2``; a known ``vds`` scales it to
        the device's own drain bias (:meth:`~.gmid_lut.GmIdLut.gds_scale`).
        A device just above its saturation knee -- under a cascode -- has
        several times the Vdd/2 value (issue #273).  The read stops at the
        device's Vdsat: below it the device would be in triode, so the level
        estimate that supplied ``vds`` (every device saturated) has failed,
        and the knee value keeps the gain on the over-predicting side.

        :param dtype: ``"nmos"`` or ``"pmos"``.
        :param w_um: gate width in µm.
        :param l_um: gate length in µm.
        :param ids: drain current in A (sign ignored).
        :param vds: the device's quiescent ``|Vds|`` in V, or ``None`` to
            keep the table's ``Vds = Vdd/2`` value.
        :returns: gds in A/V.
        """
        gm_id = self._gm_id_at(dtype, w_um, l_um, ids)
        gm = gm_id * abs(ids)
        gds = gm / self.lut.gm_gds(dtype, gm_id, l_um)
        if vds is not None:
            vds = max(vds, self.lut.vdsat(dtype, gm_id, l_um))
            gds *= self.lut.gds_scale(dtype, gm_id, l_um, vds)
        return gds

    def gmb(self, dtype, w_um, l_um, ids, vsb):
        """Body transconductance ``gm·(gmbs/gm)`` read from the LUT at ``vsb``.

        :param dtype: ``"nmos"`` or ``"pmos"``.
        :param w_um: gate width in µm.
        :param l_um: gate length in µm.
        :param ids: drain current in A (sign ignored).
        :param vsb: source-to-bulk reverse bias in V.
        :returns: gmbs in A/V; ``0.0`` when the table has no Vsb axis.
        """
        gm_id = self._gm_id_at(dtype, w_um, l_um, ids)
        return gm_id * abs(ids) * self.lut.gmb_gm(dtype, gm_id, l_um, vsb)

    def vds_sat(self, dtype, w_um, l_um, ids):
        """Saturation overdrive ``VDS,sat`` read from the LUT (V).

        :param dtype: ``"nmos"`` or ``"pmos"``.
        :param w_um: gate width in µm.
        :param l_um: gate length in µm.
        :param ids: drain current in A (sign ignored).
        :returns: ``VDS,sat`` in V.
        """
        return self.lut.vdsat(dtype, self._gm_id_at(dtype, w_um, l_um, ids), l_um)

    def cgs(self, dtype, w_um, l_um):
        """``(2/3)·W·L·Cox`` from the tech's ``cox`` (:func:`~.device_model.cgs`).

        Read from ``cox`` rather than inverted out of the LUT's ``ft``: the two
        agree to within tens of percent on the PDK nodes, and taking the process
        constant keeps this primitive identical across both backends.

        :param dtype: ``"nmos"`` or ``"pmos"``.
        :param w_um: gate width in µm.
        :param l_um: gate length in µm.
        :returns: the gate-source capacitance in F, or ``0.0`` when the tech
            has no ``cox``.
        """
        return cgs(mosfet_params(self.tech, dtype).cox, w_um, l_um)

    def cgg(self, dtype, w_um, l_um, ids):
        """``gm/(2π·fT)`` read from the LUT at the operating gm/Id -- the
        simulator's own gate capacitance there -- or :meth:`cgs` when the
        table has no ``fT``.

        :param dtype: ``"nmos"`` or ``"pmos"``.
        :param w_um: gate width in µm.
        :param l_um: gate length in µm.
        :param ids: drain current in A (sign ignored).
        :returns: the total gate capacitance in F.
        """
        gm_id = self._gm_id_at(dtype, w_um, l_um, ids)
        ft = self.lut.ft(dtype, gm_id, l_um)
        if ft <= 0:
            return self.cgs(dtype, w_um, l_um)
        return gm_id * abs(ids) / (2.0 * math.pi * ft)

    def gate_caps(self, dtype: str, w_um: float, l_um: float,
                  ids: float) -> tuple[float, float]:
        """The gate's capacitance to the source and to the drain, as a small
        signal sees them.

        Read from the table's AC-measured grids, which include the overlap
        capacitances (:meth:`~.gmid_lut.GmIdLut.gate_caps_per_w`).  A table
        without them gives the older estimate: :meth:`cgs`, and for the
        drain what :meth:`cgg` has over it.

        :param dtype: ``"nmos"`` or ``"pmos"``.
        :param w_um: the device's width in µm.
        :param l_um: its length in µm.
        :param ids: its drain current in A.
        :returns: ``(Cgs, Cgd)`` in F; ``Cgs`` is to the source and the bulk
            together.
        """
        per_w = self.lut.gate_caps_per_w(dtype, self._gm_id_at(dtype, w_um, l_um, ids), l_um)
        if per_w is None:
            cgs = self.cgs(dtype, w_um, l_um)
            return cgs, max(self.cgg(dtype, w_um, l_um, ids) - cgs, 0.0)
        return per_w[0] * w_um, per_w[1] * w_um

    def cdb(self, dtype, w_um):
        """``W·cdb`` from the tech's ``cdb`` (:func:`~.device_model.cdb`).

        :param dtype: ``"nmos"`` or ``"pmos"``.
        :param w_um: gate width in µm.
        :returns: the drain-bulk junction capacitance in F, or ``0.0`` when
            the tech has no ``cdb``.
        """
        return cdb(mosfet_params(self.tech, dtype).cdb, w_um)

    def vgs(self, dtype, w_um, l_um, ids):
        """Gate-source voltage from the LUT, signed +ve NMOS / −ve PMOS.

        :param dtype: ``"nmos"`` or ``"pmos"``.
        :param w_um: gate width in µm.
        :param l_um: gate length in µm.
        :param ids: drain current in A (sign ignored).
        :returns: ``Vgs`` in V.
        """
        mag = self.lut.vgs(dtype, self._gm_id_at(dtype, w_um, l_um, ids), l_um)
        return mag if dtype == "nmos" else -mag

    def body_vth_shift(self, dtype, vsb):
        """Body-effect ``ΔVth`` from the tech's ``gamma``/``phi``
        (:func:`~.device_model.body_vth_shift`).

        :param dtype: ``"nmos"`` or ``"pmos"``.
        :param vsb: source-to-bulk reverse bias in V; negative (forward
            bias) counts as ``0``.
        :returns: the threshold rise in V, never negative.
        """
        p = mosfet_params(self.tech, dtype)
        return body_vth_shift(p.gamma, p.phi, vsb)

    def gm_ceiling(self, dtype, ids, l_um):
        """Weak-inversion gm ceiling ``max_gm_id·|Id|`` from the table.

        :param dtype: ``"nmos"`` or ``"pmos"``.
        :param ids: drain current in A (sign ignored).
        :param l_um: gate length in µm.
        :returns: the most gm the device can reach at that current, in A/V.
        """
        return self.lut.max_gm_id(dtype, l_um) * abs(ids)

    def gds_estimate(self, dtype, ids, role):
        """Geometry-free gds from the role's nominal operating point.

        :param dtype: ``"nmos"`` or ``"pmos"``.
        :param ids: drain current in A (sign ignored).
        :param role: the device's role: ``"signal"``, ``"current_source"``
            or ``"cascode"``; it picks the policy's length and gm/Id.
        :returns: gds in A/V, at the table's ``Vds = Vdd/2``.
        """
        l_um = self.role_length(role)
        gm_id = (self.policy.signal_nominal_gmid if role == SIGNAL
                 else self._role_gm_id(role))
        gm = gm_id * abs(ids)
        return gm / self.lut.gm_gds(dtype, gm_id, l_um)

    def realized_gm(self, dtype, gm_req, ids):
        """``gm_req``, floored at the table's strongest-inversion gm/Id.

        The forward pass solves W from the gm/Id target, so there is no grid
        ceiling to anticipate — but :meth:`geometry_for` never goes below the
        table's smallest gm/Id, so a request under ``gm_id_axis[0]·|Id|`` is
        delivered at that floor (e.g. gf180 at 10 µA: 60 µS for a 16 µS ask).

        :param dtype: ``"nmos"`` or ``"pmos"`` (unused).
        :param gm_req: the transconductance asked for, in A/V.
        :param ids: drain current in A (sign ignored).
        :returns: the gm the geometry will deliver, in A/V.
        """
        return max(gm_req, float(self.lut.gm_id_axis[0]) * abs(ids))

    def width_for_gm(self, dtype, gm, ids, l_um):
        """The table width of a signal device sized for ``gm``
        (:meth:`geometry_for`).

        :param dtype: ``"nmos"`` or ``"pmos"``.
        :param gm: the transconductance to reach, in A/V.
        :param ids: drain current in A.
        :param l_um: gate length in µm.
        :returns: the gate width in µm, not snapped to the grid.
        """
        return self.geometry_for(dtype, ids, SIGNAL, gm, l_um=l_um).w_um

    # -- geometry inversion (procedural sizer) -----------------------------
    def geometry_for(
        self, dtype: str, ids: float, role: str, gm_target: float | None = None,
        *, gm_id: float | None = None, l_um: float | None = None,
        gm_id_min: float | None = None,
    ) -> GeomResult:
        """Choose the width and length of one device from its current, its
        role and an optional gm target.

        The inverse of the primitives above, which read a known geometry.  The
        length comes from the role, the gm/Id from the gm target or the role,
        and the width from the table: ``W = |ids| / (Id/W)`` at that gm/Id and
        length.

        :param dtype: ``"nmos"`` or ``"pmos"``.
        :param ids: Drain current in A.
        :param role: :data:`~.device_model.SIGNAL`,
            :data:`~.device_model.CURRENT_SOURCE` or :data:`~.device_model.CASCODE`.
        :param gm_target: Transconductance in A/V a signal device must reach.
            Its gm/Id is then ``gm_target / |ids|``, kept inside the table's
            range.  Ignored for the other roles and when ``ids`` is not
            positive.
        :param gm_id: gm/Id in 1/V for a device with no gm target.  ``None``
            uses the policy's cascode value for a cascode and its
            current-source value otherwise.
        :param l_um: Channel length in µm.  ``None`` uses the role's policy
            length.
        :param gm_id_min: Lower limit on the gm/Id in 1/V, for any role.  A
            higher gm/Id means a lower Vdsat, so this protects output swing;
            on a signal device it can only raise gm.
        :returns: The geometry and the gm/Id it was sized at.  ``gm_id_capped``
            is ``True`` when the target needed more gm/Id than the table has,
            so the device will fall short of ``gm_target``.  The width is not
            snapped to the grid.
        """
        l_um = l_um if l_um is not None else self.role_length(role)
        capped = False
        if role != SIGNAL or not gm_target or ids <= 0:
            gm_id = gm_id if gm_id is not None else self._role_gm_id(role)
        else:
            gm_id = gm_target / abs(ids)
            ceiling = self.lut.max_gm_id(dtype, l_um)
            if gm_id > ceiling:
                gm_id, capped = ceiling, True
            gm_id = max(gm_id, float(self.lut.gm_id_axis[0]))
        if gm_id_min is not None:
            gm_id = max(gm_id, gm_id_min)
        idw = self.lut.id_per_w(dtype, gm_id, l_um)
        w_um = abs(ids) / idw if idw > 0 else self.tech.width.max
        return GeomResult(w_um=w_um, l_um=l_um, gm_id=gm_id, gm_id_capped=capped)

    def resize(self, dtype: str, s: TransistorSizing, gm_id: float,
               snap: Callable[[float], float]) -> TransistorSizing | None:
        """A sized device moved to another gm/Id, at the same current and length.

        The width is read from the table, ``W = |Id| / (Id/W)`` at ``gm_id``,
        and ``Vgs`` and ``Vdsat`` are read again at that width.

        :param dtype: ``"nmos"`` or ``"pmos"``.
        :param s: the device's sizing; its ref, length and current are kept.
        :param gm_id: the gm/Id to run at, in 1/V.
        :param snap: puts the width on the grid.  ``tech.width.snap`` caps it
            at the widest single device; ``tech.width.snap_total`` leaves a
            wider total, which the netlist builds from parallel fingers.
        :returns: the new sizing, or ``None`` when the table gives no current
            density at ``gm_id``.
        """
        idw = self.lut.id_per_w(dtype, gm_id, s.l_um)
        if idw <= 0:
            return None
        return sized_transistor(self, s.ref, dtype, snap(abs(s.ids_a) / idw),
                                s.l_um, s.ids_a)
