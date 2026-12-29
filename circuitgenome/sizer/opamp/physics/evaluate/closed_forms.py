"""Closed-form amplifier metrics: quick textbook estimates of gain, bandwidth,
phase margin, slew rate, power, CMRR and PSRR.

Each function is one formula.  Multi-stage GBW, phase margin and pole damping
are read off the open-loop model instead
(:mod:`~circuitgenome.sizer.opamp.physics.loop.open_loop_response`), which solves
the circuit numerically; the forms here cover a single stage, the fallbacks,
and the metrics a formula states exactly.

Units are SI: currents in A, voltages in V, transconductances in A/V,
capacitances in F, frequencies in Hz, power in W.
"""
from __future__ import annotations

import math

from ...bench_limits import AC_LOOP_LIMIT_DB, AC_START_HZ


def open_loop_gain_db(stage_gains: list[float]) -> float:
    """Total open-loop DC gain in dB: the product of the stage gains.

    A0 = 20·log10(\\|Π A_j\\|)

    :param stage_gains: Each stage's voltage gain ``gm·Rout`` (sign ignored).
    :returns: ``-inf`` when any stage gain is zero.
    """
    product = math.prod(stage_gains)
    return 20.0 * math.log10(abs(product)) if product != 0.0 else -math.inf


#: Highest DC gain in dB the open-loop AC bench can read, for a design with
#: no predicted GBW.  The bench reads the gain at 1 mHz
#: (:data:`~circuitgenome.sizer.opamp.bench_limits.AC_START_HZ`), which is the DC
#: gain only while the dominant pole ``GBW/A0`` sits above it.  180 dB is that
#: limit at 1 MHz, the lowest GBW the example specs ask for.  On GF180 the
#: bench reads three-stage designs at 145–165 dB within a few dB of the
#: prediction, and probes up to 196 dB without railing (#287).
OPEN_LOOP_GAIN_CEILING_DB = 180.0


def open_loop_gain_measurable(
    gain_db: float | None, ceiling_db: float = OPEN_LOOP_GAIN_CEILING_DB,
    gbw_hz: float | None = None,
) -> bool:
    """Whether the open-loop AC bench can read this much DC gain.

    The bench reads the gain at its first sweep point,
    :data:`~circuitgenome.sizer.opamp.bench_limits.AC_START_HZ` (1 mHz).  Once
    the dominant pole ``GBW/A0`` falls below that point, it reads less than
    the DC gain.  So with a GBW the limit is ``20·log10(GBW / 1 mHz)``
    (160 dB at 100 kHz, 180 dB at 1 MHz), capped at
    :data:`~circuitgenome.sizer.opamp.bench_limits.AC_LOOP_LIMIT_DB` (≈ 212 dB),
    where the bench's DC feedback loop closes.  This is advice only: the
    predicted gain is still reported and SPICE has the last word.

    :param gain_db: Predicted open-loop DC gain in dB, or ``None`` when none
        was computed (counts as measurable).
    :param ceiling_db: The limit in dB when ``gbw_hz`` is unknown.
    :param gbw_hz: Predicted gain-bandwidth product in Hz, or ``None``.
    :returns: ``True`` when the bench can read the gain.
    """
    if gain_db is None:
        return True
    if gbw_hz is not None and gbw_hz > 0:
        ceiling_db = min(20.0 * math.log10(gbw_hz / AC_START_HZ),
                         AC_LOOP_LIMIT_DB)
    return gain_db <= ceiling_db


def unity_gain_bw(gm1_a_v: float, cc_f: float, *, gain: float = 1.0) -> float:
    """Gain-bandwidth product (GBW) in Hz of a Miller-compensated amplifier,
    textbook form.

    GBW = gain·gm1 / (2π·Cc)

    This is where the loop gain falls to 1 when one capacitor sets the only
    pole.  Other poles near it pull the real crossing lower; the open-loop
    model (:class:`~.open_loop_response.OpenLoopResponse`) includes that.

    :param gm1_a_v: Input-pair transconductance in A/V.
    :param cc_f: Compensation cap in F (``CL`` for a single-stage OTA).
    :param gain: Gain of the output buffer, e.g. ~0.88 for an NMOS source
        follower on GF180; ``1.0`` without a buffer.
    :returns: The gain-bandwidth product in Hz.
    """
    return gain * gm1_a_v / (2.0 * math.pi * cc_f)


def phase_margin_single_stage_deg(gbw_hz: float, mirror_pole_hz: float) -> float:
    """Phase margin in degrees of a single-stage OTA (the load cap is the
    compensation).

    PM = 90° − arctan(GBW / f_mirror)

    Phase margin starts at 180°.  The output node is the main pole and, by the
    GBW, has used up 90° of it.  The current-mirror node is the next pole; at
    the GBW it takes another arctan(GBW / f_mirror).  A mirror pole far above
    the GBW leaves PM near 90°; a GBW equal to f_mirror leaves 45°.

    Derivation: :doc:`/theory/single_stage_phase_margin`.

    :param gbw_hz: Unity-gain bandwidth in Hz (``gm1/(2π·CL)``).
    :param mirror_pole_hz: Current-mirror node pole in Hz,
        ``1/(2π·R_mirror·C_mirror)``.
    :returns: The phase margin in degrees.
    """
    # The output (main) pole has used up 90° of the 180° by the GBW.
    remaining_phase_deg = 180.0 - 90.0

    # The current-mirror pole's extra phase lag at the GBW.
    phase_lag_deg = math.degrees(math.atan(gbw_hz / mirror_pole_hz))

    return remaining_phase_deg - phase_lag_deg


def phase_margin_two_stage_deg(
    gm1: float, gm2: float, cc_f: float, cl_f: float
) -> float:
    """Phase margin in degrees of a two-stage Miller op-amp.

    PM = 90° − arctan(gm1·CL / (gm2·Cc))

    Phase margin starts at 180°.  The main pole, set by the Miller cap Cc,
    has used up 90° by the GBW (gm1/Cc).  The output pole (gm2/CL) takes the
    arctan term.

    A sizing estimate, used to choose gm2.  It reads 2–5° high; the reported
    phase margin comes from :class:`~.open_loop_response.OpenLoopResponse`.

    Derivation: :doc:`/theory/two_stage_phase_margin`.

    :param gm1: Input-pair transconductance in A/V.
    :param gm2: Second-stage transconductance in A/V.
    :param cc_f: Compensation cap in F.
    :param cl_f: Load capacitance in F.
    :returns: The phase margin in degrees.
    """
    return 90.0 - math.degrees(math.atan(gm1 * cl_f / (gm2 * cc_f)))


def phase_margin_three_stage_deg(
    gm1: float, gm2: float, gm3: float,
    cc1_f: float, cc2_f: float, cl_f: float,
) -> float:
    """Phase margin in degrees of a three-stage nested-Miller (NMC) op-amp.

    PM = 90° − arctan(ωt / ωp2) − arctan(ωt / ωp3),
    with ωt = gm1/Cc1, ωp2 = gm2/Cc2, ωp3 = gm3/CL

    Phase margin starts at 180°.  The main pole, set by the outer Miller cap
    Cc1, has used up 90° by the GBW (ωt).  The inner Miller loop's pole (ωp2)
    and the output pole (ωp3) each take one arctan term.

    A rough estimate: the last two poles can interact and ring, which it
    cannot see, and it ran 15–35° pessimistic in SPICE.  The reported phase
    margin comes from :class:`~.open_loop_response.OpenLoopResponse`, for
    nested Miller and reversed nested Miller alike.

    Derivation: :doc:`/theory/three_stage_phase_margin`.

    :param gm1: Input-pair transconductance in A/V.
    :param gm2: Second-stage transconductance in A/V.
    :param gm3: Third-stage transconductance in A/V.
    :param cc1_f: Outer compensation cap in F.
    :param cc2_f: Inner compensation cap in F.
    :param cl_f: Load capacitance in F.
    :returns: The phase margin in degrees.
    """
    wt = gm1 / cc1_f
    lag2 = math.degrees(math.atan(wt * cc2_f / gm2))
    lag3 = math.degrees(math.atan(wt * cl_f / gm3))
    return 90.0 - lag2 - lag3


def slew_rate_vps(current_a: float, cap_f: float) -> float:
    """Slew rate in V/s of one node: how fast a fixed current can charge its
    capacitance.

    SR = I / C

    An amplifier slews at the pace of its slowest node (for example the tail
    current into the Miller cap); the metrics take the minimum over nodes.

    :param current_a: Current available to the node in A.
    :param cap_f: Capacitance it charges in F.
    :returns: The slew rate in V/s.
    """
    return current_a / cap_f


def quiescent_power(vdd: float, vss: float, supply_currents_a: list[float]) -> float:
    """Power in W drawn from the supplies with no signal.

    P = (VDD − VSS)·Σ\\|I\\|

    :param vdd: Positive supply in V.
    :param vss: Negative supply in V.
    :param supply_currents_a: Currents drawn from the positive supply in A
        (sign ignored).
    :returns: The quiescent power in W.
    """
    return (vdd - vss) * sum(abs(i) for i in supply_currents_a)


def cmrr_db(gm1: float, gd_tail: float) -> float:
    """Common-mode rejection ratio in dB: how well the amplifier ignores a
    signal on both inputs at once.

    CMRR ≈ gm1 / (2·gd_tail)

    First-order: only the tail current source's leakage is counted.

    :param gm1: Input-pair transconductance in A/V.
    :param gd_tail: Output conductance of the tail current source in A/V.
    :returns: ``inf`` for an ideal tail (``gd_tail == 0``).
    """
    if gd_tail == 0.0:
        return math.inf
    return 20.0 * math.log10(gm1 / (2.0 * gd_tail))


def psrr_db_approx(gm2: float, gd_bias: float) -> float:
    """Positive-supply rejection (PSRR+) in dB: how well the output ignores
    ripple on VDD.

    PSRR+ ≈ gm2 / gd_bias

    PSRR+ is the signal gain over the supply gain, ``A_sig / A_dd``.  The
    signal ``v_in`` on the second stage's gate and the ripple ``v_dd`` on VDD
    each push a current into the output node, whose resistance is
    ``R_out``::

        A_sig = v_out / v_in = i_sig·R_out / v_in
              = (gm2·v_in)·R_out / v_in     = gm2·R_out
        A_dd  = v_out / v_dd = i_leak·R_out / v_dd
              = (gd_bias·v_dd)·R_out / v_dd = gd_bias·R_out

        PSRR+ = A_sig / A_dd = gm2 / gd_bias

    Both currents meet the same ``R_out``, so it cancels.

    A rough estimate for a simple two-stage op-amp: it counts one leak path,
    through the bias device, and leaves out the first stage's gain.  SPICE
    gives the real value.

    :param gm2: Second-stage transconductance in A/V.
    :param gd_bias: Output conductance of the second stage's bias device in
        A/V.
    :returns: ``inf`` for an ideal bias device (``gd_bias == 0``).
    """
    if gd_bias == 0.0:
        return math.inf
    return 20.0 * math.log10(gm2 / gd_bias)
