"""The square-law backend: the Shichman-Hodges formulas (SPICE ``level=1``)
and the :class:`SquareLawModel` that puts them behind
:class:`~.device_model.DeviceModel`.

Used for a technology with no gm/Id table (the built-in generic one).  Each
formula is a closed-form textbook one for a single transistor: its gm, output
conductance and voltages.  The class binds a technology's ``µCox``, ``vth``
and ``λ`` to them.

Units are SI unless the name says otherwise: currents in A, voltages in V,
transconductances in A/V.  Widths and lengths are in µm.
"""
from __future__ import annotations

import math

from ..models import TechParams
from .device_model import body_vth_shift, cdb, cgs, mosfet_params

# ---------------------------------------------------------------------------
# The formulas
# ---------------------------------------------------------------------------


def gm(mu_cox: float, w_um: float, l_um: float, ids_a: float) -> float:
    r"""Transconductance in A/V: how strongly the gate voltage steers the
    drain current.

    gm = √(2·µCox·(W/L)·\|IDS\|)

    The square law has no upper limit; see :func:`gm_ceiling` for the real
    one.

    :param mu_cox: Process transconductance µCox in A/V².
    :param w_um: Gate width in µm.
    :param l_um: Gate length in µm.
    :param ids_a: Drain current in A (sign ignored).
    :returns: gm in A/V.
    """
    return math.sqrt(2.0 * mu_cox * (w_um / l_um) * abs(ids_a))


# Highest gm/IDS a real device reaches, in 1/V (weak-inversion limit
# IDS/(n·φt), n ≈ 1.5, φt ≈ 0.0259 V at 300 K; measured ≈ 25 on PTM).
_GM_OVER_ID_MAX = 25.0


def gm_ceiling(ids_a: float) -> float:
    """Highest gm in A/V a device can reach at this current.

    gm_max = 25 /V · \\|IDS\\|

    :func:`gm` keeps growing with W/L, but a real device tops out at
    gm/IDS ≈ 25 /V, in weak inversion.  Without this cap the sizer would
    promise gm the device cannot deliver.

    :param ids_a: Drain current in A (sign ignored).
    :returns: The gm ceiling in A/V.
    """
    return _GM_OVER_ID_MAX * abs(ids_a)


def gd(lam: float, ids_a: float) -> float:
    r"""Output conductance in A/V: how much drain current changes per volt
    of drain voltage.

    gd = λ·\|IDS\|

    :param lam: Channel-length modulation λ in 1/V (positive).
    :param ids_a: Drain current in A (sign ignored).
    :returns: gd in A/V.
    """
    return lam * abs(ids_a)


def vgs_from_ids(
    mu_cox: float, w_um: float, l_um: float, ids_a: float, vth: float
) -> float:
    """Gate-source voltage in V that makes the device carry ``ids_a``.

    VGS = Vth ± √(2·\\|IDS\\|·L / (µCox·W))

    Solves IDS = (µCox/2)·(W/L)·(VGS−Vth)² for VGS, in saturation and
    ignoring λ.

    :param mu_cox: Process transconductance µCox in A/V².
    :param w_um: Gate width in µm.
    :param l_um: Gate length in µm.
    :param ids_a: Drain current in A (sign ignored).
    :param vth: Threshold voltage in V (negative for PMOS).
    :returns: Signed like ``vth``: positive for NMOS, negative for PMOS.
    """
    overdrive = math.sqrt(2.0 * abs(ids_a) * l_um / (mu_cox * w_um))
    return math.copysign(abs(vth) + overdrive, vth)


def vds_sat(mu_cox: float, w_um: float, l_um: float, ids_a: float) -> float:
    r"""Smallest \|VDS\| in V that keeps the device in saturation.

    VDS_sat = VGS − Vth = √(2·\|IDS\|·L / (µCox·W))

    :param mu_cox: Process transconductance µCox in A/V².
    :param w_um: Gate width in µm.
    :param l_um: Gate length in µm.
    :param ids_a: Drain current in A (sign ignored).
    :returns: Always positive.
    """
    return math.sqrt(2.0 * abs(ids_a) * l_um / (mu_cox * w_um))


# ---------------------------------------------------------------------------
# The backend: each primitive is a call into a formula above
# ---------------------------------------------------------------------------


class SquareLawModel:
    """Shichman-Hodges (square-law) primitives, each a call into a formula above."""

    def __init__(self, tech: TechParams):
        """Bind the technology whose ``µCox``/``vth``/``λ`` drive the square law.

        :param tech: the technology.
        """
        self.tech = tech

    def gm(self, dtype, w_um, l_um, ids):
        """Square-law gm ``√(2·µCox·(W/L)·|Id|)`` (:func:`~.square_law_model.gm`).

        :param dtype: ``"nmos"`` or ``"pmos"``.
        :param w_um: gate width in µm.
        :param l_um: gate length in µm.
        :param ids: drain current in A (sign ignored).
        :returns: gm in A/V.
        """
        return gm(mosfet_params(self.tech, dtype).mu_cox, w_um, l_um, ids)

    def gds(self, dtype, w_um, l_um, ids, vds=None):
        """Square-law gds ``λ·|Id|`` — geometry- and ``vds``-independent.

        :param dtype: ``"nmos"`` or ``"pmos"``.
        :param w_um: gate width in µm (unused).
        :param l_um: gate length in µm (unused).
        :param ids: drain current in A (sign ignored).
        :param vds: the device's quiescent ``|Vds|`` in V (unused).
        :returns: gds in A/V.
        """
        return gd(mosfet_params(self.tech, dtype).lam, ids)

    def gmb(self, dtype, w_um, l_um, ids, vsb):
        """``0.0``: the square-law card this backend is verified against is
        emitted with ``gamma=0`` (see ``spice.netlist._emit_model``).

        :param dtype: ``"nmos"`` or ``"pmos"`` (unused).
        :param w_um: gate width in µm (unused).
        :param l_um: gate length in µm (unused).
        :param ids: drain current in A (unused).
        :param vsb: source-to-bulk reverse bias in V (unused).
        :returns: ``0.0`` A/V.
        """
        return 0.0

    def vds_sat(self, dtype, w_um, l_um, ids):
        """Square-law saturation overdrive (:func:`~.square_law_model.vds_sat`).

        :param dtype: ``"nmos"`` or ``"pmos"``.
        :param w_um: gate width in µm.
        :param l_um: gate length in µm.
        :param ids: drain current in A (sign ignored).
        :returns: ``VDS,sat`` in V, always positive.
        """
        return vds_sat(mosfet_params(self.tech, dtype).mu_cox, w_um, l_um, ids)

    def cgs(self, dtype, w_um, l_um):
        """``(2/3)·W·L·Cox`` from the tech's ``cox`` (:func:`~.device_model.cgs`).

        :param dtype: ``"nmos"`` or ``"pmos"``.
        :param w_um: gate width in µm.
        :param l_um: gate length in µm.
        :returns: the gate-source capacitance in F, or ``0.0`` when the tech
            has no ``cox``.
        """
        return cgs(mosfet_params(self.tech, dtype).cox, w_um, l_um)

    def cgg(self, dtype, w_um, l_um, ids):
        """:meth:`cgs`: the square law carries no inversion level.

        :param dtype: ``"nmos"`` or ``"pmos"``.
        :param w_um: gate width in µm.
        :param l_um: gate length in µm.
        :param ids: drain current in A (unused).
        :returns: the total gate capacitance in F.
        """
        return self.cgs(dtype, w_um, l_um)

    def gate_caps(self, dtype, w_um, l_um, ids):
        """``(cgs, 0.0)``: the square law has no separate gate-drain
        capacitance.

        :param dtype: ``"nmos"`` or ``"pmos"``.
        :param w_um: the device's width in µm.
        :param l_um: its length in µm.
        :param ids: its drain current in A (unused).
        :returns: ``(Cgs, Cgd)`` in F.
        """
        return self.cgs(dtype, w_um, l_um), 0.0

    def cdb(self, dtype, w_um):
        """``W·cdb`` from the tech's ``cdb`` (:func:`~.device_model.cdb`).

        :param dtype: ``"nmos"`` or ``"pmos"``.
        :param w_um: gate width in µm.
        :returns: the drain-bulk junction capacitance in F, or ``0.0`` when
            the tech has no ``cdb``.
        """
        return cdb(mosfet_params(self.tech, dtype).cdb, w_um)

    def vgs(self, dtype, w_um, l_um, ids):
        """Square-law gate-source voltage (:func:`~.square_law_model.vgs_from_ids`).

        :param dtype: ``"nmos"`` or ``"pmos"``.
        :param w_um: gate width in µm.
        :param l_um: gate length in µm.
        :param ids: drain current in A (sign ignored).
        :returns: ``Vgs`` in V, positive for NMOS and negative for PMOS.
        """
        p = mosfet_params(self.tech, dtype)
        return vgs_from_ids(p.mu_cox, w_um, l_um, ids, p.vth)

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
        """Weak-inversion gm ceiling ``25·|Id|`` (dtype/L-independent).

        :param dtype: ``"nmos"`` or ``"pmos"`` (unused).
        :param ids: drain current in A (sign ignored).
        :param l_um: gate length in µm (unused).
        :returns: the most gm the device can reach at that current, in A/V.
        """
        return gm_ceiling(ids)

    def gds_estimate(self, dtype, ids, role):
        """Geometry-free gds ``λ·|Id|`` — ``role`` is irrelevant under the square law.

        :param dtype: ``"nmos"`` or ``"pmos"``.
        :param ids: drain current in A (sign ignored).
        :param role: the device's role (unused).
        :returns: gds in A/V.
        """
        return gd(mosfet_params(self.tech, dtype).lam, ids)

    def realized_gm(self, dtype, gm_req, ids):
        """``gm_req`` inflated to the integer W grid CP-SAT will round up to.

        CP-SAT constrains ``gm ≥ gm_req`` over integer W steps, so the solved
        pair delivers the ceiling, not the request.  A downstream requirement
        (the PM-derived gm2) must anticipate that or the built amplifier misses
        the spec its own constraints were satisfied against.

        :param dtype: ``"nmos"`` or ``"pmos"``.
        :param gm_req: the transconductance asked for, in A/V.
        :param ids: drain current in A.
        :returns: the gm in A/V of the narrowest on-grid width that reaches
            ``gm_req`` at the technology's shortest length, the width kept
            inside the technology's range.
        """
        p = mosfet_params(self.tech, dtype)
        lhs = 2.0 * p.mu_cox * ids
        l_min, w_step = self.tech.length.min, self.tech.width.step
        w_um = math.ceil(gm_req ** 2 * l_min / (lhs * w_step)) * w_step
        w_um = min(max(w_um, self.tech.width.min), self.tech.width.max)
        return math.sqrt(lhs * w_um / l_min)

    def width_for_gm(self, dtype, gm, ids, l_um):
        """The square law solved for the width: ``W = gm²·L / (2·µCox·Id)``.

        :param dtype: ``"nmos"`` or ``"pmos"``.
        :param gm: the transconductance to reach, in A/V.
        :param ids: drain current in A.
        :param l_um: gate length in µm.
        :returns: the gate width in µm, neither snapped to the grid nor kept
            inside the technology's range.
        """
        return gm * gm * l_um / (2.0 * mosfet_params(self.tech, dtype).mu_cox * ids)
