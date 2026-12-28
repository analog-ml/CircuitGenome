"""Public entry point: run every metric testbench on a sized circuit."""
from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from ..models import OPAMP_METRICS, SizingSpec
from ...models import SizingResult, TechParams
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
from ...spice.netlist import dut, inject_sizes, parse_subckt, unsized_mos_refs
from .op import _bias_diagnostic
from .rig import Bench, _Topo


def simulate_metrics(netlist_text: str, result: SizingResult,
                     tech: TechParams, spec: SizingSpec,
                     corner: str | None = None) -> dict[str, float | None]:
    """Return SPICE-measured metrics, keyed like the predicted ones.

    Keys: every row of :data:`~circuitgenome.sizer.opamp.models.OPAMP_METRICS`
    (``gain_db``, ``gbw_hz``, ``phase_margin_deg``, ``slew_rate_vps``,
    ``power_w``, ``cmrr_db``, ``psrr_db``, ``output_swing_max_v``,
    ``output_swing_min_v``).  Missing/failed measurements are ``None``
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

    :param netlist_text: the circuit's flat netlist, unsized.
    :param result: its sizing, written into the simulated netlist.
    :param tech: the technology it was sized in, whose device models the
        decks include.
    :param spec: the spec, read for the supply in V, the bias current in A,
        the load in F, the input common mode in V and the slew-rate target.
    :param corner: the PDK library corner, or ``None`` for the nominal one.
    :returns: metric key -> the measured value in the unit its key names
        (dB, Hz, °, V/s, W, V), or ``None`` when it was not measured; plus a
        ``"notes"`` list of plain-language remarks when any bench left one.
    """
    name, ports, body = parse_subckt(netlist_text)
    unsized = unsized_mos_refs(body, result)
    body = inject_sizes(body, result)
    body_dut = dut(tech, name, body, corner)
    topo = _Topo(ports)
    bench = Bench(name, ports, body_dut, topo, vdd=spec.vdd, ibias=spec.ibias,
                  cl=spec.cl, vcm=spec.vcm)

    out: dict[str, float | None] = {metric.key: None for metric in OPAMP_METRICS}
    notes: list[str] = []
    if unsized:
        notes.append("unsized MOSFET(s) in the simulation deck (simulator "
                     f"default W/L applies): {', '.join(unsized)}")
    polarity = None
    ac_clean = False

    @contextmanager
    def noting_failure(label: str) -> Iterator[None]:
        """Run one bench; a bench that raises leaves its metric empty and a
        note behind, and the benches after it still run.

        :param label: the bench's name, as the note spells it.
        :yields: nothing; the ``with`` block is the bench to run.
        """
        try:
            yield
        except Exception as e:
            notes.append(f"{label} bench failed: {type(e).__name__}: {e}")

    with noting_failure("power"):
        out["power_w"] = _measure_power(bench)
    with noting_failure("AC gain"):
        g, gbw, pm, reason, polarity = _measure_ac(bench)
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
    with noting_failure("slew-rate"):
        out["slew_rate_vps"] = _measure_sr(
            bench, polarity=polarity, sr_hint=spec.slew_rate_min_vps)
    with noting_failure("output-swing"):
        out["output_swing_max_v"], out["output_swing_min_v"] = \
            _measure_swing(bench, polarity=polarity)
    # CMRR/PSRR are relative to the differential gain: without a clean Adm
    # measurement the ratio is garbage-on-garbage, so they stay None.
    if ac_clean and topo.fd:
        if tech.spice_lib and tech.spice_lib.mismatch_switch:
            with noting_failure("CMRR/PSRR"):
                mc_bodies = [dut(tech, name, body, corner, mismatch_seed=s)
                             for s in _MISMATCH_SEEDS]
                out["cmrr_db"], out["psrr_db"], skipped = _measure_fd_rejection(
                    bench, mc_bodies, polarity)
                if skipped:
                    notes.append(
                        f"CMRR/PSRR: {skipped} of {len(mc_bodies)} mismatch "
                        "draws did not settle at a live operating point "
                        "(output railed, or both outputs collapsed to a rail) "
                        "and were left out")
        else:
            notes.append(f"CMRR/PSRR not measured: {tech.name} has no device "
                         "mismatch model, and a matched fully-differential "
                         "circuit rejects common mode and supply exactly")
    elif ac_clean:
        with noting_failure("CMRR"):
            out["cmrr_db"] = _measure_cmrr(bench, polarity=polarity,
                                           adm_db=out["gain_db"])
        with noting_failure("PSRR"):
            out["psrr_db"] = _measure_psrr(bench, polarity=polarity,
                                           adm_db=out["gain_db"])
    if notes:
        out["notes"] = notes  # type: ignore[assignment]  # advisory, not a metric
    return out
