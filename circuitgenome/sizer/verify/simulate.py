"""Public entry point: run every metric testbench on a sized circuit."""
from __future__ import annotations

from ..models import SizingResult, SizingSpec, TechParams
from .benches.ac import _measure_ac
from .benches.power import _measure_power
from .benches.rejection import (
    _MISMATCH_SEEDS,
    _measure_cmrr,
    _measure_fd_rejection,
    _measure_psrr,
)
from .benches.slew import _measure_sr
from .benches.swing import _measure_swing
from .netlist import _dut, _inject_sizes, _parse_subckt, unsized_mos_refs
from .op import _bias_diagnostic
from .rig import _Topo


def simulate_metrics(netlist_text: str, result: SizingResult,
                     tech: TechParams, spec: SizingSpec,
                     corner: str | None = None) -> dict[str, float | None]:
    """Return SPICE-measured metrics, mirroring ``evaluate_metrics`` keys.

    Keys: ``power_w``, ``gain_db``, ``gbw_hz``, ``phase_margin_deg``,
    ``slew_rate_vps``, ``output_swing_max_v``, ``output_swing_min_v``,
    ``cmrr_db``, ``psrr_db``.  Missing/failed measurements are ``None``
    (CMRR/PSRR need a measured differential gain first).  Fully-differential
    CMRR/PSRR are the worst case over seeded PDK mismatch draws (a draw that
    does not settle at a live operating point is left out, with a note), and
    ``None`` on a tech without a mismatch model (``spice_lib.mismatch_switch``):
    a matched FD circuit rejects common mode and supply exactly.
    Fully-differential slew rate and swing are per output, like the
    single-ended ones.  A fully-differential design can
    report a phase margin ≤ 0 — a real instability, flagged in ``notes``;
    the single-ended bench discards one as a corrupt sweep.  Every bench
    loads each output with ``spec.cl`` — the load ``evaluate_metrics``
    predicts against.  ``corner`` overrides the PDK library corner (foundry
    techs only); ``None`` uses the tech's nominal corner.
    """
    name, ports, body = _parse_subckt(netlist_text)
    unsized = unsized_mos_refs(body, result)
    body = _inject_sizes(body, result)
    body_dut = _dut(tech, name, body, corner)
    topo = _Topo(ports)
    vdd = spec.vdd
    ibias = spec.ibias
    vcm = (spec.vdd + spec.vss) / 2.0
    args = (name, ports, body_dut, topo, vdd, ibias, spec.cl, vcm)

    out: dict[str, float | None] = {
        "power_w": None, "gain_db": None, "gbw_hz": None,
        "phase_margin_deg": None, "slew_rate_vps": None,
        "output_swing_max_v": None, "output_swing_min_v": None,
        "cmrr_db": None, "psrr_db": None,
    }
    notes: list[str] = []
    if unsized:
        notes.append("unsized MOSFET(s) in the simulation deck (simulator "
                     f"default W/L applies): {', '.join(unsized)}")
    polarity = None
    ac_clean = False
    def _oops(bench: str, e: Exception) -> None:
        notes.append(f"{bench} bench failed: {type(e).__name__}: {e}")

    try:
        out["power_w"] = _measure_power(*args)
    except Exception as e:
        _oops("power", e)
    try:
        g, gbw, pm, reason, polarity = _measure_ac(*args)
        out["gain_db"], out["gbw_hz"], out["phase_margin_deg"] = g, gbw, pm
        ac_clean = reason is None   # positive gain from an uncorrupted sweep
        if pm is not None and pm <= 0:
            notes.append(f"phase margin {pm:.0f}° ≤ 0 — the amplifier is "
                         f"unstable at its {spec.cl * 1e12:g} pF load")
        if reason:
            notes.append(reason + " (GBW/PM not measurable)")
            bias = _bias_diagnostic(netlist_text, result, tech, spec)
            if bias:
                notes.append(bias)
    except Exception as e:
        _oops("AC gain", e)
    try:
        out["slew_rate_vps"] = _measure_sr(
            *args, polarity=polarity, sr_hint=spec.slew_rate_min_vps)
    except Exception as e:
        _oops("slew-rate", e)
    try:
        out["output_swing_max_v"], out["output_swing_min_v"] = \
            _measure_swing(*args, polarity=polarity)
    except Exception as e:
        _oops("output-swing", e)
    # CMRR/PSRR are relative to the differential gain: without a clean Adm
    # measurement the ratio is garbage-on-garbage, so they stay None.
    if ac_clean and topo.fd:
        if tech.spice_lib and tech.spice_lib.mismatch_switch:
            try:
                mc_bodies = [_dut(tech, name, body, corner, mismatch_seed=s)
                             for s in _MISMATCH_SEEDS]
                out["cmrr_db"], out["psrr_db"], skipped = _measure_fd_rejection(
                    name, ports, mc_bodies, topo, vdd, ibias, spec.cl, vcm,
                    polarity)
                if skipped:
                    notes.append(
                        f"CMRR/PSRR: {skipped} of {len(mc_bodies)} mismatch "
                        "draws did not settle at a live operating point "
                        "(output railed, or both outputs collapsed to a rail) "
                        "and were left out")
            except Exception as e:
                _oops("CMRR/PSRR", e)
        else:
            notes.append(f"CMRR/PSRR not measured: {tech.name} has no device "
                         "mismatch model, and a matched fully-differential "
                         "circuit rejects common mode and supply exactly")
    elif ac_clean:
        try:
            out["cmrr_db"] = _measure_cmrr(*args, polarity=polarity,
                                           adm_db=out["gain_db"])
        except Exception as e:
            _oops("CMRR", e)
        try:
            out["psrr_db"] = _measure_psrr(*args, polarity=polarity,
                                           adm_db=out["gain_db"])
        except Exception as e:
            _oops("PSRR", e)
    if notes:
        out["notes"] = notes  # type: ignore[assignment]  # advisory, not a metric
    return out
