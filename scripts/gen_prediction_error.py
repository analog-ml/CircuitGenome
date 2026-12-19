#!/usr/bin/env python3
"""Regenerate the predicted-vs-measured prediction-error page for the docs.

The gm/Id sizer *predicts* each sized circuit's performance from its lookup
table; ngspice *measures* it on the foundry PDK.  This tool quantifies how far
apart the two land -- the **prediction error**, always measured − predicted --
for a fixed-seed random sample of circuits from every topology template, and
snapshots the result into the docs:

* ``docs/prediction_error/tables.inc`` -- provenance, coverage and
  per-metric error tables, ``.. include::``-d by the hand-written
  ``docs/prediction_error.rst`` (which carries the commentary);
* ``docs/prediction_error/<metric>.svg`` -- one box plot per metric;
* ``docs/_extra/prediction_error_explorer/index.html`` -- an interactive
  predicted-vs-measured scatter (plotly.js from its CDN).

Each circuit type the designer designs gets its own sample and section
(:class:`Profile`): the op-amp's (the default), the LDO's, the comparator's,
the VCO's, the active filter's, the bandgap reference's, the charge pump's
and the sample-and-hold's.  The other seven's outputs live under
``docs/prediction_error/<type>/`` and render as the page's "LDO regulators",
"Comparators", "VCOs", "Active filters", "Bandgap references", "Charge pumps"
and "Sample-and-holds" sections.  ``--type ldo``, ``--type comparator``,
``--type vco``, ``--type filter``, ``--type bandgap``, ``--type charge_pump``
or ``--type sample_hold`` selects one; each set is every circuit the
synthesizer builds (972 LDOs with ``--n 324``, 24 comparators, 6 VCOs, 2,052
low-pass filters with ``--n 648``, 30 bandgaps, 8 charge pumps, 1,134
sample-and-holds with ``--n 972``) and has no interactive explorer.
``--type ldo-capless`` is the LDOs again, at the capacitor-less benchmark
(``docs/prediction_error/ldo_capless/``), and ``--type filter-highpass`` the
2,052 high-pass filters at the high-pass benchmark
(``docs/prediction_error/filter_highpass/``, with ``--n 648``).

Sizing and simulating the sample takes ~1 s of ngspice per circuit -- minutes
with one process per template on an idle machine, hours on a busy one -- so the
work is split in two.  ``run`` sizes and simulates, appending one CSV row per circuit to
``docs/prediction_error/results/<template>.csv`` (checked in); it skips
circuits already present, so a killed run resumes where it stopped, and
templates can run as separate processes in parallel.  ``render`` rebuilds the
tables, figures and explorer from those CSVs in seconds::

    python scripts/gen_prediction_error.py run [--type ldo|ldo-capless|comparator|vco|filter|filter-highpass|bandgap|charge_pump|sample_hold] [--template NAME ...]
    python scripts/gen_prediction_error.py render [--type ldo|ldo-capless|comparator|vco|filter|filter-highpass|bandgap|charge_pump|sample_hold]

``render`` needs matplotlib (``uv sync --group docs-data``); the Sphinx build
itself does not -- it only includes the checked-in outputs.
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import os
import random
import subprocess
import time
from dataclasses import dataclass, replace
from datetime import date
from pathlib import Path
from typing import Callable

ROOT = Path(__file__).resolve().parent.parent
DOCS = ROOT / "docs"
DATA_DIR = DOCS / "prediction_error"
RESULTS_DIR = DATA_DIR / "results"
RUN_INFO = DATA_DIR / "run.json"
TABLES = DATA_DIR / "tables.inc"  # not .rst: Sphinx must not build it standalone
EXPLORER = DOCS / "_extra" / "prediction_error_explorer" / "index.html"

TECH = "gf180mcu"
SPEC = "docs/prediction_error/spec.yaml"  # spec_01_easy, swing relaxed
N_PER_TEMPLATE = 100
SEED = 0

# key → (error unit, error form), in the order the page and the CSV columns
# list the metrics.  "abs" errors stay in the metric's own unit (dB / degrees /
# volts); "rel" errors are a percentage of the predicted value, for metrics
# that span decades across templates.
_ERROR_FORMS: dict[str, tuple[str, str]] = {
    "gain_db": ("dB", "abs"),
    "gbw_hz": ("%", "rel"),
    "phase_margin_deg": ("°", "abs"),
    "slew_rate_vps": ("%", "rel"),
    "power_w": ("%", "rel"),
    "output_swing_max_v": ("V", "abs"),
    "output_swing_min_v": ("V", "abs"),
    "cmrr_db": ("dB", "abs"),
    "psrr_db": ("dB", "abs"),
}


def _metrics() -> dict[str, tuple[str, str, str]]:
    """key → (label, error unit, error form), the label being the sizer's own
    (``circuitgenome.sizer.OPAMP_METRIC``)."""
    from circuitgenome.sizer import OPAMP_METRIC
    return {key: (OPAMP_METRIC[key].label, unit, form)
            for key, (unit, form) in _ERROR_FORMS.items()}


METRICS: dict[str, tuple[str, str, str]] = _metrics()

# A design whose predicted gain exceeds the open-loop bench ceiling (where its
# dominant pole drops below the bench's first 1 mHz point) cannot be read by
# that bench, so these measurements are a bench artefact, not a model error --
# they are left out of the statistics for such circuits.
OPEN_LOOP_METRICS = {"gain_db", "gbw_hz", "phase_margin_deg"}

# Per-circuit outcome; only "simulated" rows carry measured metrics.
OUTCOMES = ("simulated", "sizing_failed", "bias_infeasible_sizer",
            "bias_infeasible_spice", "error")

COLUMNS = (["template", "index", "variants", "outcome", "detail",
            "open_loop_measurable", "seconds"]
           + [f"pred_{k}" for k in METRICS] + [f"meas_{k}" for k in METRICS])

# The LDO's metrics, as _ERROR_FORMS: dropout and output error in volts;
# regulation, quiescent current and droop, which span decades across error
# amplifiers, relative.
_LDO_ERROR_FORMS: dict[str, tuple[str, str]] = {
    "dropout_v": ("V", "abs"),
    "loop_gain_db": ("dB", "abs"),
    "phase_margin_deg": ("°", "abs"),
    "line_reg_v_per_v": ("%", "rel"),
    "load_reg_v_per_a": ("%", "rel"),
    "iq_a": ("%", "rel"),
    "psrr_db": ("dB", "abs"),
    "droop_v": ("%", "rel"),
    "vout_error_v": ("V", "abs"),
}

# The outcomes an LDO row can have: the LDO has no SPICE .op gate of its own.
LDO_OUTCOMES = ("simulated", "sizing_failed", "bias_infeasible_sizer", "error")


def _ldo_metrics() -> dict[str, tuple[str, str, str]]:
    """key → (label, error unit, error form), the label being the LDO sizer's
    own (``circuitgenome.sizer.ldo.LDO_METRICS``)."""
    from circuitgenome.sizer.ldo import LDO_METRICS as table
    labels = {m.key: m.label for m in table}
    return {key: (labels[key], unit, form) for key, (unit, form) in _LDO_ERROR_FORMS.items()}


LDO_METRICS: dict[str, tuple[str, str, str]] = _ldo_metrics()

# The comparator's metrics, as _ERROR_FORMS: the first four relative, since
# the delay, energy and reset time span decades across tail currents, and the
# offset across device areas; the ends of the input common-mode range in
# volts; the kickback charge relative, since it follows the input pair's area;
# the noise relative, since it follows the capacitance it is integrated on.
_COMPARATOR_ERROR_FORMS: dict[str, tuple[str, str]] = {
    "delay_s": ("%", "rel"),
    "energy_j": ("%", "rel"),
    "reset_s": ("%", "rel"),
    "offset_sigma_v": ("%", "rel"),
    "input_cm_min_v": ("V", "abs"),
    "input_cm_max_v": ("V", "abs"),
    "kickback_c": ("%", "rel"),
    "noise_sigma_v": ("%", "rel"),
}

# The outcomes a comparator row can have: a comparator that decides any of the
# bench's decisions the wrong way is measured but its pairs do not count.
COMPARATOR_OUTCOMES = ("simulated", "sizing_failed", "bias_infeasible_sizer",
                       "wrong_decisions", "error")


def _comparator_metrics() -> dict[str, tuple[str, str, str]]:
    """key → (label, error unit, error form), the label being the comparator
    sizer's own (``circuitgenome.sizer.comparator.COMPARATOR_METRICS``)."""
    from circuitgenome.sizer.comparator import COMPARATOR_METRICS as table
    labels = {m.key: m.label for m in table}
    return {key: (labels[key], unit, form)
            for key, (unit, form) in _COMPARATOR_ERROR_FORMS.items()}


COMPARATOR_METRICS: dict[str, tuple[str, str, str]] = _comparator_metrics()

# The VCO's metrics, as _ERROR_FORMS: frequency, power, tuning gain, supply
# sensitivity and period jitter relative; the linearity, a ratio between 0
# and 1, and the phase noise, in dB, as differences.
_VCO_ERROR_FORMS: dict[str, tuple[str, str]] = {
    "f_low_hz": ("%", "rel"),
    "f_high_hz": ("%", "rel"),
    "power_w": ("%", "rel"),
    "kvco_hz_per_v": ("%", "rel"),
    "kvco_linearity": ("ratio", "abs"),
    "supply_pushing_hz_per_v": ("%", "rel"),
    "period_jitter_s": ("%", "rel"),
    "phase_noise_dbc_hz": ("dB", "abs"),
}

# The outcomes a VCO row can have: a ring that does not oscillate rail to rail
# is measured but its pairs do not count.
VCO_OUTCOMES = ("simulated", "sizing_failed", "bias_infeasible_sizer",
                "not_oscillating", "error")


def _vco_metrics() -> dict[str, tuple[str, str, str]]:
    """key → (label, error unit, error form), the label being the VCO sizer's
    own (``circuitgenome.sizer.vco.VCO_METRICS``)."""
    from circuitgenome.sizer.vco import VCO_METRICS as table
    labels = {m.key: m.label for m in table}
    return {key: (labels[key], unit, form) for key, (unit, form) in _VCO_ERROR_FORMS.items()}


VCO_METRICS: dict[str, tuple[str, str, str]] = _vco_metrics()


# The filter's metrics, as _ERROR_FORMS: the cutoff error is a fraction, so
# its difference is in percentage points; the gain error, the peaking and the
# stopband attenuation are in dB; the power is relative.
_FILTER_ERROR_FORMS: dict[str, tuple[str, str]] = {
    "f_cutoff_error": ("points", "points"),
    "gain_error_db": ("dB", "abs"),
    "peaking_db": ("dB", "abs"),
    "stopband_atten_db": ("dB", "abs"),
    "power_w": ("%", "rel"),
}

# The outcomes a filter row can have.
FILTER_OUTCOMES = ("simulated", "sizing_failed", "bias_infeasible_sizer", "error")


def _filter_metrics() -> dict[str, tuple[str, str, str]]:
    """key → (label, error unit, error form), the label being the filter
    sizer's own (``circuitgenome.sizer.filter.FILTER_METRICS``)."""
    from circuitgenome.sizer.filter import FILTER_METRICS as table
    labels = {m.key: m.label for m in table}
    return {key: (labels[key], unit, form)
            for key, (unit, form) in _FILTER_ERROR_FORMS.items()}


FILTER_METRICS: dict[str, tuple[str, str, str]] = _filter_metrics()


# The bandgap's metrics, as _ERROR_FORMS: the output error in volts, the PSRR
# in dB and the phase margin in degrees as differences; the drift, the line
# regulation and the supply current, which span a decade across op-amps,
# relative.
_BANDGAP_ERROR_FORMS: dict[str, tuple[str, str]] = {
    "vref_error_v": ("V", "abs"),
    "temp_drift_ppm_per_c": ("%", "rel"),
    "line_reg_v_per_v": ("%", "rel"),
    "psrr_db": ("dB", "abs"),
    "supply_current_a": ("%", "rel"),
    "phase_margin_deg": ("°", "abs"),
}

# The outcomes a bandgap row can have: one that does not start up is not
# measured further, so it has no pairs.
BANDGAP_OUTCOMES = ("simulated", "sizing_failed", "no_startup", "error")


def _bandgap_metrics() -> dict[str, tuple[str, str, str]]:
    """key → (label, error unit, error form), the label being the bandgap
    sizer's own (``circuitgenome.sizer.bandgap.BANDGAP_METRICS``)."""
    from circuitgenome.sizer.bandgap import BANDGAP_METRICS as table
    labels = {m.key: m.label for m in table}
    return {key: (labels[key], unit, form)
            for key, (unit, form) in _BANDGAP_ERROR_FORMS.items()}


BANDGAP_METRICS: dict[str, tuple[str, str, str]] = _bandgap_metrics()


# The charge pump's metrics, as _ERROR_FORMS.  Only the three its sizer
# predicts are here: the current error and the mismatch are fractions, so
# their differences are in percentage points; the power is relative.  The two
# pulse-charge metrics are measured only and have no error to take.
_CHARGE_PUMP_ERROR_FORMS: dict[str, tuple[str, str]] = {
    "current_error": ("points", "points"),
    "current_mismatch": ("points", "points"),
    "power_w": ("%", "rel"),
}

# The outcomes a charge pump row can have.
CHARGE_PUMP_OUTCOMES = ("simulated", "sizing_failed", "bias_infeasible_sizer", "error")


def _charge_pump_metrics() -> dict[str, tuple[str, str, str]]:
    """key → (label, error unit, error form), the label being the charge pump
    sizer's own (``circuitgenome.sizer.charge_pump.CHARGE_PUMP_METRICS``)."""
    from circuitgenome.sizer.charge_pump import CHARGE_PUMP_METRICS as table
    labels = {m.key: m.label for m in table}
    return {key: (labels[key], unit, form)
            for key, (unit, form) in _CHARGE_PUMP_ERROR_FORMS.items()}


CHARGE_PUMP_METRICS: dict[str, tuple[str, str, str]] = _charge_pump_metrics()


# The sample-and-hold's metrics, as _ERROR_FORMS: all four relative.  The
# pedestal and the tracking error are millivolts or less and span a hundred
# to one across the circuits, so a difference in volts would say little.
_SAMPLE_HOLD_ERROR_FORMS: dict[str, tuple[str, str]] = {
    "acquisition_time_s": ("%", "rel"),
    "pedestal_v": ("%", "rel"),
    "tracking_error_v": ("%", "rel"),
    "power_w": ("%", "rel"),
}

# The outcomes a sample-and-hold row can have.
SAMPLE_HOLD_OUTCOMES = ("simulated", "sizing_failed", "bias_infeasible_sizer", "error")


def _sample_hold_metrics() -> dict[str, tuple[str, str, str]]:
    """key → (label, error unit, error form), the label being the
    sample-and-hold sizer's own
    (``circuitgenome.sizer.sample_hold.SAMPLE_HOLD_METRICS``)."""
    from circuitgenome.sizer.sample_hold import SAMPLE_HOLD_METRICS as table
    labels = {m.key: m.label for m in table}
    return {key: (labels[key], unit, form)
            for key, (unit, form) in _SAMPLE_HOLD_ERROR_FORMS.items()}


SAMPLE_HOLD_METRICS: dict[str, tuple[str, str, str]] = _sample_hold_metrics()


def columns(metrics: dict) -> list[str]:
    """The CSV columns of a profile's rows.

    :param metrics: the profile's metrics.
    :returns: the column names, the op-amp's :data:`COLUMNS` for its metrics.
    """
    return (["template", "index", "variants", "outcome", "detail",
             "open_loop_measurable", "seconds"]
            + [f"pred_{k}" for k in metrics] + [f"meas_{k}" for k in metrics])


# --------------------------------------------------------------------- run --

def sample_indices(count: int, n: int, seed: int, template: str) -> list[int]:
    """The sorted 1-based enumeration indices sampled from one template.

    Seeded per template, so adding or re-running one template never shifts
    another's sample; a template with fewer than ``n`` circuits is taken whole.
    """
    rng = random.Random(f"{seed}:{template}")
    return sorted(rng.sample(range(1, count + 1), min(n, count)))


def _evaluate(template, index, netlist_text, variants, topology, tech, spec):
    """Size one circuit and, when its bias is sound, measure it in ngspice."""
    from circuitgenome.recognizer import assign_slots, parse, recognize
    from circuitgenome.sizer import (check_bias_soundness, simulate_metrics,
                                     size_circuit)

    row = {"template": template, "index": index,
           "variants": ";".join(f"{s}={v}" for s, v in variants.items())}
    t0 = time.monotonic()
    try:
        parsed = parse(netlist_text)
        sr = recognize(parsed)
        result = size_circuit(parsed, sr, assign_slots(sr, topology),
                              topology, tech, spec)
        if not result.transistors or result.solver_status not in (
                "GMID", "OPTIMAL", "FEASIBLE"):
            row.update(outcome="sizing_failed", detail=result.solver_status)
        else:
            row.update({f"pred_{k}": result.metrics.get(k) for k in METRICS})
            row["open_loop_measurable"] = result.open_loop_gain_measurable
            if not result.bias_feasible:
                row.update(outcome="bias_infeasible_sizer",
                           detail=next(iter(result.warnings), ""))
            else:
                ok, reason = check_bias_soundness(netlist_text, result, tech, spec)
                if not ok:
                    row.update(outcome="bias_infeasible_spice", detail=reason or "")
                else:
                    sim = simulate_metrics(netlist_text, result, tech, spec)
                    row.update({f"meas_{k}": sim.get(k) for k in METRICS})
                    row.update(outcome="simulated",
                               detail="; ".join(sim.get("notes") or []))
    except Exception as e:  # record and keep the run going
        row.update(outcome="error", detail=f"{type(e).__name__}: {e}")
    row["seconds"] = round(time.monotonic() - t0, 1)
    return row


def _evaluate_ldo(template, index, netlist_text, variants, circuit, tech, spec):
    """Size one LDO from its synthesized circuit and, when the sizer finds it
    biasable, measure it in ngspice."""
    from circuitgenome.sizer.ldo import simulate_ldo, size_ldo

    row = {"template": template, "index": index,
           "variants": ";".join(f"{s}={v}" for s, v in variants.items())}
    t0 = time.monotonic()
    try:
        try:
            result = size_ldo(circuit, tech, spec)
        except ValueError as e:
            row.update(outcome="sizing_failed", detail=str(e))
        else:
            row.update({f"pred_{k}": result.metrics.get(k) for k in LDO_METRICS})
            if not result.bias_feasible:
                row.update(outcome="bias_infeasible_sizer",
                           detail=next(iter(result.warnings), ""))
            else:
                sim = simulate_ldo(netlist_text, result, tech, spec)
                row.update({f"meas_{k}": sim.get(k) for k in LDO_METRICS})
                row.update(outcome="simulated", detail="; ".join(sim.get("notes") or []))
    except Exception as e:  # record and keep the run going
        row.update(outcome="error", detail=f"{type(e).__name__}: {e}")
    row["seconds"] = round(time.monotonic() - t0, 1)
    return row


def _evaluate_comparator(template, index, netlist_text, variants, circuit, tech, spec):
    """Size one comparator from its synthesized circuit and, when the sizer
    finds headroom for its tail switch, measure it in ngspice."""
    from circuitgenome.sizer.comparator import simulate_comparator, size_comparator

    row = {"template": template, "index": index,
           "variants": ";".join(f"{s}={v}" for s, v in variants.items())}
    t0 = time.monotonic()
    try:
        try:
            result = size_comparator(circuit, tech, spec)
        except ValueError as e:
            row.update(outcome="sizing_failed", detail=str(e))
        else:
            row.update({f"pred_{k}": result.metrics.get(k) for k in COMPARATOR_METRICS})
            if not result.bias_feasible:
                row.update(outcome="bias_infeasible_sizer",
                           detail=next(iter(result.warnings), ""))
            else:
                sim = simulate_comparator(netlist_text, result, tech, spec)
                row.update({f"meas_{k}": sim.get(k) for k in COMPARATOR_METRICS})
                wrong = sim.get("wrong_decisions")
                if wrong:
                    row.update(outcome="wrong_decisions",
                               detail=f"{wrong} of the bench's decisions the wrong way")
                else:
                    row.update(outcome="simulated",
                               detail="; ".join(sim.get("notes") or []))
    except Exception as e:  # record and keep the run going
        row.update(outcome="error", detail=f"{type(e).__name__}: {e}")
    row["seconds"] = round(time.monotonic() - t0, 1)
    return row


def _evaluate_vco(template, index, netlist_text, variants, circuit, tech, spec):
    """Size one VCO from its synthesized circuit and, when ``vctrl_min`` turns
    its starving devices on, measure it in ngspice."""
    from circuitgenome.sizer.vco import simulate_vco, size_vco

    row = {"template": template, "index": index,
           "variants": ";".join(f"{s}={v}" for s, v in variants.items())}
    t0 = time.monotonic()
    try:
        try:
            result = size_vco(circuit, tech, spec)
        except ValueError as e:
            row.update(outcome="sizing_failed", detail=str(e))
        else:
            row.update({f"pred_{k}": result.metrics.get(k) for k in VCO_METRICS})
            if not result.bias_feasible:
                row.update(outcome="bias_infeasible_sizer",
                           detail=next(iter(result.warnings), ""))
            else:
                sim = simulate_vco(netlist_text, result, tech, spec)
                row.update({f"meas_{k}": sim.get(k) for k in VCO_METRICS})
                stalled = sim.get("not_oscillating")
                if stalled:
                    row.update(outcome="not_oscillating",
                               detail="no rail-to-rail swing at vctrl = "
                                      + ", ".join(f"{v:g} V" for v in stalled))
                else:
                    row.update(outcome="simulated",
                               detail="; ".join(sim.get("notes") or []))
    except Exception as e:  # record and keep the run going
        row.update(outcome="error", detail=f"{type(e).__name__}: {e}")
    row["seconds"] = round(time.monotonic() - t0, 1)
    return row


def _evaluate_filter(template, index, netlist_text, variants, circuit, tech, spec):
    """Size one filter from its synthesized circuit and, when its op-amp sizes
    and biases, measure it in ngspice."""
    from circuitgenome.sizer.filter import simulate_filter, size_filter

    row = {"template": template, "index": index,
           "variants": ";".join(f"{s}={v}" for s, v in variants.items())}
    t0 = time.monotonic()
    try:
        try:
            result = size_filter(circuit, tech, spec)
        except ValueError as e:
            row.update(outcome="sizing_failed", detail=str(e))
        else:
            row.update({f"pred_{k}": result.metrics.get(k) for k in FILTER_METRICS})
            if not result.transistors:
                row.update(outcome="sizing_failed", detail=result.solver_status)
            elif not result.bias_feasible:
                row.update(outcome="bias_infeasible_sizer",
                           detail=next(iter(result.warnings), ""))
            else:
                sim = simulate_filter(netlist_text, result, tech, spec)
                row.update({f"meas_{k}": sim.get(k) for k in FILTER_METRICS})
                row.update(outcome="simulated", detail="; ".join(sim.get("notes") or []))
    except Exception as e:  # record and keep the run going
        row.update(outcome="error", detail=f"{type(e).__name__}: {e}")
    row["seconds"] = round(time.monotonic() - t0, 1)
    return row


def _evaluate_bandgap(template, index, netlist_text, variants, circuit, tech, spec):
    """Size one bandgap from its synthesized circuit and, when its op-amp
    sizes, measure it in ngspice; one that does not start up has no
    measurement."""
    from circuitgenome.sizer.bandgap import simulate_bandgap, size_bandgap

    row = {"template": template, "index": index,
           "variants": ";".join(f"{s}={v}" for s, v in variants.items())}
    t0 = time.monotonic()
    try:
        result = size_bandgap(circuit, tech, spec)
        row.update({f"pred_{k}": result.metrics.get(k) for k in BANDGAP_METRICS})
        if not result.metrics:
            row.update(outcome="sizing_failed", detail=result.solver_status)
        else:
            sim = simulate_bandgap(netlist_text, result, tech, spec)
            if sim["started"] is None:          # the start-up run gave no result
                row.update(outcome="error", detail="; ".join(sim["notes"]))
            elif not sim["started"]:
                row.update(outcome="no_startup", detail="does not start up")
            else:
                row.update({f"meas_{k}": sim.get(k) for k in BANDGAP_METRICS})
                row.update(outcome="simulated", detail="; ".join(sim.get("notes") or []))
    except Exception as e:  # record and keep the run going
        row.update(outcome="error", detail=f"{type(e).__name__}: {e}")
    row["seconds"] = round(time.monotonic() - t0, 1)
    return row


def _evaluate_charge_pump(template, index, netlist_text, variants, circuit, tech, spec):
    """Size one charge pump from its synthesized circuit and, when it sizes
    and its bias generator is feasible, measure it in ngspice."""
    from circuitgenome.sizer.charge_pump import simulate_charge_pump, size_charge_pump

    row = {"template": template, "index": index,
           "variants": ";".join(f"{s}={v}" for s, v in variants.items())}
    t0 = time.monotonic()
    try:
        result = size_charge_pump(circuit, tech, spec)
        row.update({f"pred_{k}": result.metrics.get(k) for k in CHARGE_PUMP_METRICS})
        if not result.transistors:
            row.update(outcome="sizing_failed", detail=next(iter(result.warnings), ""))
        elif not result.bias_feasible:
            row.update(outcome="bias_infeasible_sizer",
                       detail=next(iter(result.warnings), ""))
        else:
            sim = simulate_charge_pump(netlist_text, result, tech, spec)
            row.update({f"meas_{k}": sim.get(k) for k in CHARGE_PUMP_METRICS})
            row.update(outcome="simulated", detail="; ".join(sim.get("notes") or []))
    except Exception as e:  # record and keep the run going
        row.update(outcome="error", detail=f"{type(e).__name__}: {e}")
    row["seconds"] = round(time.monotonic() - t0, 1)
    return row


def _evaluate_sample_hold(template, index, netlist_text, variants, circuit, tech, spec):
    """Size one sample-and-hold from its synthesized circuit and, when its
    follower sizes and biases, measure it in ngspice."""
    from circuitgenome.sizer.sample_hold import simulate_sample_hold, size_sample_hold

    row = {"template": template, "index": index,
           "variants": ";".join(f"{s}={v}" for s, v in variants.items())}
    t0 = time.monotonic()
    try:
        result = size_sample_hold(circuit, tech, spec)
        row.update({f"pred_{k}": result.metrics.get(k) for k in SAMPLE_HOLD_METRICS})
        if not result.metrics:
            row.update(outcome="sizing_failed", detail=result.solver_status)
        elif not result.bias_feasible:
            row.update(outcome="bias_infeasible_sizer",
                       detail=next(iter(result.warnings), ""))
        else:
            sim = simulate_sample_hold(netlist_text, result, tech, spec)
            row.update({f"meas_{k}": sim.get(k) for k in SAMPLE_HOLD_METRICS})
            row.update(outcome="simulated", detail="; ".join(sim.get("notes") or []))
    except Exception as e:  # record and keep the run going
        row.update(outcome="error", detail=f"{type(e).__name__}: {e}")
    row["seconds"] = round(time.monotonic() - t0, 1)
    return row


def _provenance(n: int, seed: int, spec: str = SPEC) -> dict:
    """What the sample depends on, recorded in ``run.json`` for the page header."""
    commit = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT,
                            capture_output=True, text=True).stdout.strip()
    ngspice = subprocess.run(["ngspice", "-v"], capture_output=True,
                             text=True).stdout
    version = next((ln.strip("* ").split(":")[0].strip()
                    for ln in ngspice.splitlines() if "ngspice-" in ln), "ngspice")
    return {"tech": TECH, "spec": spec, "n_per_template": n, "seed": seed,
            "commit": commit, "ngspice": version, "date": date.today().isoformat()}


def run(templates: list[str] | None, n: int, seed: int,
        profile: Profile | None = None) -> None:
    """Size and simulate the sample, appending to the per-template CSVs.

    :param templates: only these templates; ``None`` for all of the type's.
    :param n: circuits per template.
    :param seed: the sampling seed.
    :param profile: the circuit type's profile; the op-amp's when ``None``.
    """
    from circuitgenome.sizer import load_tech, ngspice_available
    from circuitgenome.synthesizer import enumerate_circuits, to_flat_spice
    from circuitgenome.synthesizer.loader import load_circuit_type

    profile = profile or OPAMP
    results_dir, run_info = profile.data_dir / "results", profile.data_dir / "run.json"
    if not ngspice_available():
        raise SystemExit("ngspice not found on PATH")
    info = _provenance(n, seed, profile.spec)
    if run_info.exists():
        old = json.loads(run_info.read_text(encoding="utf-8"))
        keys = ("tech", "spec", "n_per_template", "seed")
        if any(old[k] != info[k] for k in keys):
            raise SystemExit(f"{run_info} was sampled with different settings "
                             f"{ {k: old[k] for k in keys} }; delete "
                             f"{profile.data_dir} to start a fresh sample")
    results_dir.mkdir(parents=True, exist_ok=True)
    # Atomic, so templates running as parallel processes never read it half-written.
    tmp = run_info.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(info, indent=2) + "\n", encoding="utf-8")
    tmp.replace(run_info)

    tech, spec = load_tech(TECH), profile.load_spec(ROOT / profile.spec)
    modules, topologies = load_circuit_type(profile.name)
    for topology in topologies:
        if not profile.templates(topology) or (
                templates and topology.name not in templates):
            continue
        path = results_dir / f"{topology.name}.csv"
        done = {int(r["index"]) for r in _read_csv(path)}
        count = sum(1 for _ in enumerate_circuits(topology, modules))
        todo = set(sample_indices(count, n, seed, topology.name)) - done
        print(f"{topology.name}: {len(todo)} to evaluate "
              f"({len(done)} already done, {count:,} enumerated)", flush=True)
        if not todo:
            continue
        new_file = not path.exists()
        with path.open("a", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=columns(profile.metrics))
            if new_file:
                writer.writeheader()
            for i, circuit in enumerate(enumerate_circuits(topology, modules), 1):
                if i not in todo:
                    continue
                variants = {s: v.name for s, v in circuit.variant_map.items()
                            if v is not None}
                row = profile.evaluate(topology.name, i,
                                       to_flat_spice(circuit, name=f"circuit_{i:05d}"),
                                       variants, circuit, topology, tech, spec)
                writer.writerow(row)
                f.flush()
                todo.discard(i)
                print(f"  #{i:05d} {row['outcome']:<22} {row['seconds']:>6.1f}s"
                      f"  ({len(todo)} left)", flush=True)
                if not todo:
                    break


# ------------------------------------------------------------------ analysis --

def _read_csv(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with path.open(newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def _num(text: str | None) -> float | None:
    return float(text) if text not in (None, "", "None") else None


def load_rows(results_dir: Path = RESULTS_DIR, metrics: dict = METRICS) -> list[dict]:
    """Every CSV row, with metric columns parsed to ``float | None``.

    :param results_dir: the profile's results directory.
    :param metrics: the profile's metrics.
    """
    rows = []
    for path in sorted(results_dir.glob("*.csv")):
        for r in _read_csv(path):
            r["index"] = int(r["index"])
            r["open_loop_measurable"] = r.get("open_loop_measurable") != "False"
            for k in metrics:
                r[f"pred_{k}"] = _num(r[f"pred_{k}"])
                r[f"meas_{k}"] = _num(r[f"meas_{k}"])
            rows.append(r)
    return rows


def prediction_error(metric: str, predicted: float, measured: float,
                     metrics: dict = METRICS) -> float | None:
    """measured − predicted, in the metric's error unit (see :data:`METRICS`)."""
    if metrics[metric][2] == "abs":
        return measured - predicted
    if metrics[metric][2] == "points":      # of a fraction: percentage points
        return 100.0 * (measured - predicted)
    if predicted == 0:
        return None
    return 100.0 * (measured - predicted) / abs(predicted)


def error_of(row: dict, metric: str, metrics: dict = METRICS) -> float | None:
    """The row's prediction error for ``metric``, or ``None`` when excluded.

    A pair counts only when the circuit was simulated (sized, bias sound in
    both the sizer and SPICE), both values exist, and the bench measures a
    model-comparable value: gain, GBW and phase margin need a design the
    open-loop bench can measure.  Fully-differential CMRR/PSRR count: since
    #261 the bench draws PDK device mismatch instead of reporting a
    perfectly symmetric circuit's 230-290 dB.
    """
    if row["outcome"] != "simulated":
        return None
    if metric in OPEN_LOOP_METRICS and not row["open_loop_measurable"]:
        return None
    pred, meas = row[f"pred_{metric}"], row[f"meas_{metric}"]
    if pred is None or meas is None:
        return None
    return prediction_error(metric, pred, meas, metrics)


def stats(errors: list[float]) -> dict | None:
    """n, median, p10, p90 and the signed worst (largest |error|)."""
    if not errors:
        return None
    s = sorted(errors)

    def pct(q):  # linear interpolation, as numpy.percentile's default
        pos = (len(s) - 1) * q
        lo, hi = math.floor(pos), math.ceil(pos)
        return s[lo] + (s[hi] - s[lo]) * (pos - lo)

    return {"n": len(s), "median": pct(0.5), "p10": pct(0.1), "p90": pct(0.9),
            "worst": max(s, key=abs)}


def coverage(rows: list[dict], outcomes: tuple[str, ...] = OUTCOMES) -> dict[str, int]:
    """Counts of each per-circuit outcome, plus the op-amp's two
    partial-metric flags."""
    out = {o: sum(r["outcome"] == o for r in rows) for o in outcomes}
    sim = [r for r in rows if r["outcome"] == "simulated"]
    out["sampled"] = len(rows)
    out["no_predicted_gain"] = sum(r.get("pred_gain_db") is None for r in sim)
    out["above_ceiling"] = sum(not r["open_loop_measurable"] for r in sim)
    return out


# -------------------------------------------------------------------- render --

def ordered_templates(rows: list[dict]) -> list[str]:
    """Templates present in ``rows``, grouped by stage count like the overview."""
    rank = {"one": 1, "two": 2, "three": 3}
    names = sorted({r["template"] for r in rows})
    return sorted(names, key=lambda t: (rank.get(t.split("_")[0], 9), names.index(t)))


def _fmt(metric: str, value: float, metrics: dict = METRICS) -> str:
    unit = metrics[metric][1]
    if unit == "V":
        return f"{value:+.3f}"
    if unit == "points":
        return f"{value:+.2f}"
    return f"{value:+.1f}"


def _list_table(header: list[str], body: list[list[str]], widths: str) -> list[str]:
    lines = [".. list-table::", "   :header-rows: 1", f"   :widths: {widths}", ""]
    for row in [header] + body:
        lines.append(f"   * - {row[0]}")
        lines.extend(f"     - {cell}" for cell in row[1:])
    return lines + [""]


def _stat_cells(metric: str, st: dict | None, metrics: dict = METRICS) -> list[str]:
    if st is None:
        return ["0", "—", "—", "—", "—"]
    return [str(st["n"])] + [_fmt(metric, st[k], metrics)
                             for k in ("median", "p10", "p90", "worst")]


def _opamp_intro(info: dict) -> list[str]:
    """The op-amp section's "Run" and "Which pairs count" prose.

    :param info: the run's provenance (``run.json``).
    :returns: reStructuredText lines, ending where the coverage table starts.
    """
    return [
        "Run",
        "---",
        "",
        f"* **Technology:** ``{info['tech']}`` (gm/Id sizer, foundry PDK at its",
        "  nominal corner)",
        f"* **Spec:** ``{info['spec']}`` — ``spec_01_easy`` with the output-swing",
        "  targets relaxed to 1.1 V / 2.0 V, because a buffered op-amp's",
        "  source-follower output cannot reach the easy spec's 0.25 V / 3.05 V and",
        "  the sizer refuses to size it.  The swing prediction itself does not",
        "  depend on the target.",
        f"* **Sample:** {info['n_per_template']} circuits per template, drawn at",
        f"  random (seed {info['seed']}) from each template's full enumeration;",
        "  a smaller template is taken whole",
        f"* **Run:** commit ``{info['commit']}``, {info['ngspice']},",
        f"  {info['date']}",
        "",
        "Which pairs count",
        "-----------------",
        "",
        "A circuit contributes only when it sized, its bias point is sound both",
        "in the sizer's DC check and in a SPICE ``.op``, and ngspice measured",
        "the metric.  Gain, GBW and phase margin additionally skip designs",
        "whose predicted gain is above the open-loop bench ceiling (#292: where",
        "the dominant pole drops below the bench's first 1 mHz point) — that",
        "bench cannot read them, an artefact rather than a model error.",
        "Fully-differential CMRR and PSRR are measured from PDK device",
        "mismatch draws (#261), so they count too.  The coverage table counts",
        "every circuit-level exclusion:",
        "",
    ]


def _ldo_intro(info: dict) -> list[str]:
    """The LDO section's "Run" and "Which pairs count" prose.

    :param info: the run's provenance (``run.json``).
    :returns: reStructuredText lines, ending where the coverage table starts.
    """
    return [
        "LDO run",
        "~~~~~~~",
        "",
        f"* **Technology:** ``{info['tech']}`` (gm/Id sizer, foundry PDK at its",
        "  nominal corner)",
        f"* **Spec:** ``{info['spec']}``, the LDO benchmark (#392): 3.3 V in,",
        "  1.8 V out, 10 µA–5 mA, a 45° phase-margin floor, a 50 mV droop",
        "  bound (#395), an 18 mV (1 %) output-error bound (#482), sized by",
        "  ``size_ldo`` with its bias-current loop,",
        "  its 5° design margin and, for a two-stage error amplifier, its",
        "  compensation rule (#398)",
        f"* **Sample:** every LDO the synthesizer builds, {info['n_per_template']}",
        "  at most per template (all 972)",
        f"* **Run:** commit ``{info['commit']}``, {info['ngspice']},",
        f"  {info['date']}",
        "",
        "Which LDO pairs count",
        "~~~~~~~~~~~~~~~~~~~~~",
        "",
        "An LDO contributes when it sized, the sizer found its error amplifier",
        "able to bias and to reach the pass gate's levels, and ngspice measured",
        "the metric (``simulate_ldo``; the LDO has no SPICE ``.op`` gate of its",
        "own).  The coverage table counts every circuit-level exclusion:",
        "",
    ]


def _ldo_capless_intro(info: dict) -> list[str]:
    """The capacitor-less LDO section's "Run" and "Which pairs count" prose.

    :param info: the run's provenance (``run.json``).
    :returns: reStructuredText lines, ending where the coverage table starts.
    """
    return [
        "Capacitor-less LDO run",
        "~~~~~~~~~~~~~~~~~~~~~~",
        "",
        f"* **Technology:** ``{info['tech']}`` (gm/Id sizer, foundry PDK at its",
        "  nominal corner)",
        f"* **Spec:** ``{info['spec']}``, the capacitor-less LDO benchmark",
        "  (#396): the LDO benchmark with 100 pF and no series resistance on",
        "  the output, and a 0.45 V droop bound",
        f"* **Sample:** every LDO the synthesizer builds, {info['n_per_template']}",
        "  at most per template (all 972)",
        f"* **Run:** commit ``{info['commit']}``, {info['ngspice']},",
        f"  {info['date']}",
        "",
        "Which capacitor-less LDO pairs count",
        "~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~",
        "",
        "As for the LDO benchmark: an LDO contributes when it sized, the sizer",
        "found it able to bias, and ngspice measured the metric.  The coverage",
        "table counts every circuit-level exclusion:",
        "",
    ]


def _comparator_intro(info: dict) -> list[str]:
    """The comparator section's "Run" and "Which pairs count" prose.

    :param info: the run's provenance (``run.json``).
    :returns: reStructuredText lines, ending where the coverage table starts.
    """
    return [
        "Comparator run",
        "~~~~~~~~~~~~~~",
        "",
        f"* **Technology:** ``{info['tech']}`` (gm/Id sizer and I–V table,",
        "  foundry PDK at its nominal corner)",
        f"* **Spec:** ``{info['spec']}``, the comparator benchmark (#418): 3.3 V,",
        "  a 1 mV input at 1.65 V, a 100 MHz clock, 5 fF per output, 1 ns delay",
        "  and reset bounds, a 10 mV offset bound (#424), an input",
        "  common-mode range of 1.35–1.95 V (#427), a 20 fC kickback bound",
        "  (#426), a 1 mV noise bound (#425), sized by ``size_comparator``",
        f"* **Sample:** every comparator the synthesizer builds, {info['n_per_template']}",
        "  at most per template (all 24)",
        f"* **Run:** commit ``{info['commit']}``, {info['ngspice']},",
        f"  {info['date']}",
        "",
        "Which comparator pairs count",
        "~~~~~~~~~~~~~~~~~~~~~~~~~~~~",
        "",
        "A comparator contributes when it sized, the sizer found headroom for",
        "its tail switch, ngspice measured the metric (``simulate_comparator``),",
        "and every one of the bench's decisions followed the input.  A",
        "comparator that decides the wrong way is measured but left out: the",
        "models describe a correct decision.  The coverage table counts every",
        "circuit-level exclusion:",
        "",
    ]


def _vco_intro(info: dict) -> list[str]:
    """The VCO section's "Run" and "Which pairs count" prose.

    :param info: the run's provenance (``run.json``).
    :returns: reStructuredText lines, ending where the coverage table starts.
    """
    return [
        "VCO run",
        "~~~~~~~",
        "",
        f"* **Technology:** ``{info['tech']}`` (I–V and gm/Id tables, foundry PDK",
        "  at its nominal corner)",
        f"* **Spec:** ``{info['spec']}``, the VCO benchmark (#423): 3.3 V, vctrl",
        "  1.0–3.0 V, 10 fF, at least 300 MHz at 3.0 V and under 50 MHz at 1.0 V,",
        "  with the tuning-curve bounds of #431 and a −100 dBc/Hz phase-noise",
        "  bound at 1 MHz (#430), sized by ``size_vco`` with its 70 % frequency",
        "  design margin",
        f"* **Sample:** every VCO the synthesizer builds, {info['n_per_template']}",
        "  at most per template (all 6)",
        f"* **Run:** commit ``{info['commit']}``, {info['ngspice']},",
        f"  {info['date']}",
        "",
        "Which VCO pairs count",
        "~~~~~~~~~~~~~~~~~~~~~",
        "",
        "A VCO contributes when it sized, ``vctrl_min`` turns its starving",
        "devices on, ngspice measured the metric (``simulate_vco``), and the",
        "ring oscillates rail to rail at both ends of the control range.  A",
        "ring that does not is measured but left out: the models describe a",
        "full swing.  The coverage table counts every circuit-level exclusion:",
        "",
    ]


def _filter_intro(info: dict) -> list[str]:
    """The filter section's "Run" and "Which pairs count" prose.

    :param info: the run's provenance (``run.json``).
    :returns: reStructuredText lines, ending where the coverage table starts.
    """
    return [
        "Filter run",
        "~~~~~~~~~~",
        "",
        f"* **Technology:** ``{info['tech']}`` (gm/Id table, foundry PDK at its",
        "  nominal corner)",
        f"* **Spec:** ``{info['spec']}``, the filter benchmark (#495): a 1 MHz",
        "  Butterworth low-pass at 3.3 V with 5 pF on the output, the cutoff",
        "  within 5 %, the passband gain within 0.5 dB, at most 1 dB of peaking,",
        "  at least 35 dB down at 10 MHz and at most 2 mW, sized by",
        "  ``size_filter``, which may raise the op-amp's bias current above the",
        "  spec's 20 µA",
        f"* **Sample:** every low-pass filter the synthesizer builds, {info['n_per_template']}",
        "  at most per template (all 2,052)",
        f"* **Run:** commit ``{info['commit']}``, {info['ngspice']},",
        f"  {info['date']}",
        "",
        "Which filter pairs count",
        "~~~~~~~~~~~~~~~~~~~~~~~~",
        "",
        "A filter contributes when it sized, its op-amp biases, and ngspice",
        "measured the metric (``simulate_filter``).  The prediction and the",
        "bench read the response with the same function over the same",
        "frequencies, so an error here is the model's, not the reader's.  A",
        "cutoff error counts only where the response falls 3 dB in both.  The",
        "coverage table counts every circuit-level exclusion:",
        "",
    ]


def _filter_highpass_intro(info: dict) -> list[str]:
    """The high-pass filter section's "Run" and "Which pairs count" prose.

    :param info: the run's provenance (``run.json``).
    :returns: reStructuredText lines, ending where the coverage table starts.
    """
    return [
        "High-pass filter run",
        "~~~~~~~~~~~~~~~~~~~~",
        "",
        f"* **Technology:** ``{info['tech']}`` (gm/Id table, foundry PDK at its",
        "  nominal corner)",
        f"* **Spec:** ``{info['spec']}``, the high-pass filter benchmark (#546):",
        "  a 300 kHz Butterworth high-pass at 3.3 V with 5 pF on the output, the",
        "  cutoff within 5 %, the passband gain (read at 3 MHz) within 0.5 dB, at",
        "  most 1 dB of peaking, at least 35 dB down at 30 kHz and at most 2 mW,",
        "  sized by ``size_filter``, which may raise the op-amp's bias current",
        "  above the spec's 20 µA",
        f"* **Sample:** every high-pass filter the synthesizer builds, {info['n_per_template']}",
        "  at most per template (all 2,052)",
        f"* **Run:** commit ``{info['commit']}``, {info['ngspice']},",
        f"  {info['date']}",
        "",
        "Which high-pass filter pairs count",
        "~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~",
        "",
        "As for the low-pass filters: a filter contributes when it sized, its",
        "op-amp biases, and ngspice measured the metric.  A cutoff error counts",
        "only where the response falls 3 dB below its passband level in both.",
        "The coverage table counts every circuit-level exclusion:",
        "",
    ]


def _bandgap_intro(info: dict) -> list[str]:
    """The bandgap section's "Run" and "Which pairs count" prose.

    :param info: the run's provenance (``run.json``).
    :returns: reStructuredText lines, ending where the coverage table starts.
    """
    return [
        "Bandgap run",
        "~~~~~~~~~~~",
        "",
        f"* **Technology:** ``{info['tech']}`` (gm/Id table and PNP table,",
        "  foundry PDK at its nominal corner)",
        f"* **Spec:** ``{info['spec']}``, the bandgap benchmark (#503): 1.2 V",
        "  from 3.3 V at 10 µA a branch, −40 to 125 °C, the output within 12 mV,",
        "  at most 50 ppm/°C and 2 mV/V, at least 50 dB of PSRR, at most 150 µA",
        "  and at least 45° of phase margin, sized by ``size_bandgap``",
        f"* **Sample:** every bandgap the synthesizer builds, {info['n_per_template']}",
        "  at most per template (all 30)",
        f"* **Run:** commit ``{info['commit']}``, {info['ngspice']},",
        f"  {info['date']}",
        "",
        "Which bandgap pairs count",
        "~~~~~~~~~~~~~~~~~~~~~~~~~",
        "",
        "A bandgap contributes when its op-amp sized, it started up in the",
        "bench's supply ramp, and ngspice measured the metric",
        "(``simulate_bandgap``).  One that does not start up is not measured",
        "further.  The drift is read by the same function in the prediction",
        "and in the bench.  The coverage table counts every circuit-level",
        "exclusion:",
        "",
    ]


def _charge_pump_intro(info: dict) -> list[str]:
    """The charge pump section's "Run" and "Which pairs count" prose.

    :param info: the run's provenance (``run.json``).
    :returns: reStructuredText lines, ending where the coverage table starts.
    """
    return [
        "Charge pump run",
        "~~~~~~~~~~~~~~~",
        "",
        f"* **Technology:** ``{info['tech']}`` (gm/Id table and I–V table,",
        "  foundry PDK at its nominal corner)",
        f"* **Spec:** ``{info['spec']}``, the charge pump benchmark (#508): a",
        "  50 µA pump from a 10 µA reference at 3.3 V, its output from 0.5 V to",
        "  2.8 V, read with 100 ns pulses; the currents within 3 % of 50 µA and",
        "  within 4 % of each other, a pulse's charge within 8 %, at most",
        "  300 fC left by both together and at most 250 µW, sized by",
        "  ``size_charge_pump``",
        f"* **Sample:** every charge pump the synthesizer builds, {info['n_per_template']}",
        "  at most per template (all 8)",
        f"* **Run:** commit ``{info['commit']}``, {info['ngspice']},",
        f"  {info['date']}",
        "",
        "Which charge pump pairs count",
        "~~~~~~~~~~~~~~~~~~~~~~~~~~~~~",
        "",
        "A charge pump contributes when it sized, its bias generator is",
        "feasible, and ngspice measured the metric (``simulate_charge_pump``).",
        "The prediction and the bench read the two currents with the same",
        "functions at the same output voltages.  The pulse charge error and",
        "the net charge have no prediction, so they have no pairs and no",
        "table here.  The coverage table counts every circuit-level exclusion:",
        "",
    ]


def _sample_hold_intro(info: dict) -> list[str]:
    """The sample-and-hold section's "Run" and "Which pairs count" prose.

    :param info: the run's provenance (``run.json``).
    :returns: reStructuredText lines, ending where the coverage table starts.
    """
    return [
        "Sample-and-hold run",
        "~~~~~~~~~~~~~~~~~~~",
        "",
        f"* **Technology:** ``{info['tech']}`` (gm/Id table and I–V table,",
        "  foundry PDK at its nominal corner)",
        f"* **Spec:** ``{info['spec']}``, the sample-and-hold benchmark (#513):",
        "  a 1.3 V to 2.0 V input at 3.3 V, 20 µA of bias and 1 pF on the",
        "  output, 1 µs to track and 1 µs to hold; settled within 1 mV in at",
        "  most 150 ns, a pedestal of at most 2 mV, a tracking error of at",
        "  most 15 mV and at most 600 µW, sized by ``size_sample_hold``",
        f"* **Sample:** every sample-and-hold the synthesizer builds, {info['n_per_template']}",
        "  at most per template (all 1,134)",
        f"* **Run:** commit ``{info['commit']}``, {info['ngspice']},",
        f"  {info['date']}",
        "",
        "Which sample-and-hold pairs count",
        "~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~",
        "",
        "A sample-and-hold contributes when its follower sized and biases,",
        "and ngspice measured the metric (``simulate_sample_hold``).  The",
        "prediction and the bench read the acquisition time with the same",
        "function.  The coverage table counts every circuit-level exclusion:",
        "",
    ]


def render_tables(rows: list[dict], info: dict, fig_rel: str,
                  profile: Profile | None = None) -> str:
    """The generated reStructuredText: provenance, coverage, summary, per metric.

    ``fig_rel`` is the figure directory relative to the *including* page.

    :param profile: the circuit type's profile; the op-amp's when ``None``.
    """
    profile = profile or OPAMP
    metrics, h, ref = profile.metrics, profile.heading, profile.label_prefix
    templates = ordered_templates(rows)
    by_t = {t: [r for r in rows if r["template"] == t] for t in templates}
    out = [
        ".. DO NOT EDIT -- generated by scripts/gen_prediction_error.py.",
        f".. Regenerate with `python scripts/gen_prediction_error.py render{profile.flag}`;",
        ".. re-sample with its `run` command (minutes to hours of ngspice).",
        "",
    ] + profile.intro(info)
    keys = [k for k, _ in profile.coverage_columns]
    cov_rows = []
    for t in templates:
        c = coverage(by_t[t], profile.outcomes)
        cov_rows.append([f"``{t}``"] + [str(c[k]) for k in keys])
    total = coverage(rows, profile.outcomes)
    cov_rows.append(["**All templates**"] + [f"**{total[k]}**" for k in keys])
    out += _list_table(["Template"] + [head for _, head in profile.coverage_columns],
                       cov_rows, profile.coverage_widths)

    summary_title = profile.summary_title
    out += [summary_title, h * len(summary_title), "",
            "All templates pooled.  The median is the model's systematic bias;",
            "p10–p90 is the spread; *worst* is the single largest error, signed.",
            ""]
    summary = []
    for k, (label, unit, _) in metrics.items():
        errs = [e for r in rows if (e := error_of(r, k, metrics)) is not None]
        summary.append([f":ref:`{label} <{ref}{k}>`", unit]
                       + _stat_cells(k, stats(errs), metrics))
    out += _list_table(["Metric", "Unit", "n", "Median", "p10", "p90", "Worst"],
                       summary, "30 10 10 12 12 12 14")

    for k, (label, unit, _) in metrics.items():
        heading = f"{profile.metric_heading_prefix}{label} ({unit})"
        out += [f".. _{ref}{k}:", "", heading, h * len(heading), "",
                f".. image:: {fig_rel}/{k}.svg",
                f"   :alt: Box plot of the {label.lower()} prediction error per template",
                "   :width: 100%", ""]
        body = []
        for t in templates:
            errs = [e for r in by_t[t] if (e := error_of(r, k, metrics)) is not None]
            body.append([f"``{t}``"] + _stat_cells(k, stats(errs), metrics))
        errs = [e for r in rows if (e := error_of(r, k, metrics)) is not None]
        body.append(["**All templates**"]
                    + [f"**{c}**" for c in _stat_cells(k, stats(errs), metrics)])
        out += _list_table(["Template", "n", "Median", "p10", "p90", "Worst"],
                           body, "40 10 12 12 12 14")
    return "\n".join(out).rstrip() + "\n"


def render_figures(rows: list[dict], fig_dir: Path, metrics: dict = METRICS) -> None:
    """One horizontal box plot (+ points) of the error per template, per metric."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    plt.rcParams.update({"svg.hashsalt": "prediction-error", "font.size": 9})
    blue, ink, muted = "#2a78d6", "#0b0b0b", "#52514e"
    templates = ordered_templates(rows)
    fig_dir.mkdir(parents=True, exist_ok=True)
    for k, (label, unit, _) in metrics.items():
        data = [[e for r in rows if r["template"] == t
                 and (e := error_of(r, k, metrics)) is not None] for t in templates]
        fig, ax = plt.subplots(figsize=(8, 0.38 * len(templates) + 1.1))
        fig.patch.set_facecolor("white")
        ys = list(range(len(templates), 0, -1))
        filled = [(d, y) for d, y in zip(data, ys) if d]
        if filled:
            ax.boxplot([d for d, _ in filled], positions=[y for _, y in filled],
                       vert=False, widths=0.55, whis=(10, 90), showfliers=False,
                       patch_artist=True,
                       boxprops={"facecolor": "#cde2fb", "edgecolor": blue},
                       medianprops={"color": blue, "linewidth": 2},
                       whiskerprops={"color": blue}, capprops={"color": blue})
            jitter = random.Random(k)
            for d, y in filled:
                ax.scatter(d, [y + jitter.uniform(-0.18, 0.18) for _ in d],
                           s=8, color=muted, alpha=0.45, linewidths=0, zorder=3)
        ax.axvline(0, color=ink, linewidth=1)
        # A few huge relative errors (e.g. +4000 % power) would squash every
        # other template into a sliver at zero: keep ±100 % linear, log beyond.
        if any(abs(e) > 300 for d in data for e in d):
            ax.set_xscale("symlog", linthresh=100)
        ax.set_yticks(ys)
        ax.set_yticklabels([f"{t}  (n={len(d)})" for t, d in zip(templates, data)])
        ax.set_ylim(0.4, len(templates) + 0.6)
        ax.set_xlabel(f"{label} prediction error, measured − predicted ({unit})")
        ax.grid(axis="x", color="#e4e3df", linewidth=0.8)
        ax.set_axisbelow(True)
        for side in ("top", "right"):
            ax.spines[side].set_visible(False)
        ax.tick_params(colors=muted)
        fig.tight_layout()
        fig.savefig(fig_dir / f"{k}.svg", format="svg", metadata={"Date": None})
        plt.close(fig)


def render_explorer(rows: list[dict], info: dict) -> str:
    """The standalone interactive predicted-vs-measured scatter page."""
    templates = ordered_templates(rows)
    points = {k: [] for k in METRICS}
    for r in rows:
        for k in METRICS:
            e = error_of(r, k)
            if e is not None:
                points[k].append([r["template"], r["index"],
                                  *(float(f"{v:.4g}") for v in
                                    (r[f"pred_{k}"], r[f"meas_{k}"], e))])
    variants = {f"{r['template']}#{r['index']}": r["variants"].replace(";", "<br>")
                for r in rows if r["outcome"] == "simulated"}
    data = {"metrics": {k: {"label": l, "unit": u, "log": f == "rel"}
                        for k, (l, u, f) in METRICS.items()},
            "templates": templates, "points": points, "variants": variants,
            "info": info}
    return _EXPLORER_TEMPLATE.replace("__DATA__", json.dumps(data, separators=(",", ":")))


_EXPLORER_TEMPLATE = """<!doctype html>
<!-- DO NOT EDIT -- generated by scripts/gen_prediction_error.py render. -->
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Prediction error explorer — CircuitGenome</title>
<script src="https://cdn.plot.ly/plotly-2.35.2.min.js" charset="utf-8"></script>
<style>
:root { color-scheme: light; --bg:#fcfcfb; --ink:#0b0b0b; --ink2:#52514e;
  --grid:#e4e3df; --s1:#2a78d6; --s2:#eb6834; --s3:#1baf7a; --dim:#c9c8c3; }
@media (prefers-color-scheme: dark) { :root { color-scheme: dark; --bg:#1a1a19;
  --ink:#ffffff; --ink2:#c3c2b7; --grid:#383835; --s1:#3987e5; --s2:#d95926;
  --s3:#199e70; --dim:#4a4a46; } }
body { margin:0; padding:16px clamp(16px,4vw,40px); background:var(--bg);
  color:var(--ink); font:14px/1.5 system-ui, sans-serif; }
a { color:var(--s1); }
h1 { font-size:1.4rem; margin:.4rem 0; }
p { color:var(--ink2); max-width:70ch; }
.controls { display:flex; flex-wrap:wrap; gap:12px; margin:12px 0; }
label { display:flex; flex-direction:column; font-size:.8rem; color:var(--ink2); }
select { font:inherit; padding:4px 6px; max-width:90vw; }
#plot { width:100%; height:min(75vh, 720px); }
</style>
</head>
<body>
<a href="../prediction_error.html">← CircuitGenome docs: predicted vs. measured metrics</a>
<h1>Prediction error explorer</h1>
<p id="about"></p>
<div class="controls">
  <label>Metric <select id="metric"></select></label>
  <label>Template <select id="template"></select></label>
</div>
<div id="plot"></div>
<script>
const D = __DATA__;
const css = n => getComputedStyle(document.documentElement).getPropertyValue(n).trim();
const stageOf = t => ({one:1, two:2, three:3})[t.split("_")[0]];
const metricSel = document.getElementById("metric");
const templateSel = document.getElementById("template");
for (const [k, m] of Object.entries(D.metrics)) metricSel.add(new Option(m.label, k));
templateSel.add(new Option("All templates", ""));
for (const t of D.templates) templateSel.add(new Option(t, t));
const i = D.info;
document.getElementById("about").textContent =
  `Each point is one sized circuit: x is the gm/Id sizer's predicted value, y the ` +
  `ngspice-measured one; points on the dashed line are predicted exactly. ` +
  `${i.tech}, ${i.spec}, ${i.n_per_template} circuits per template (seed ${i.seed}), ` +
  `commit ${i.commit}, ${i.ngspice}, ${i.date}.`;

function fmt(v) { return Math.abs(v) >= 1e4 || (Math.abs(v) < 1e-2 && v !== 0)
  ? v.toExponential(3) : v.toFixed(3); }

function draw() {
  const k = metricSel.value, m = D.metrics[k], pick = templateSel.value;
  const pts = D.points[k];
  const groups = pick
    ? [["Other templates", p => p[0] !== pick, css("--dim")],
       [pick, p => p[0] === pick, css("--s1")]]
    : [["1-stage", p => stageOf(p[0]) === 1, css("--s1")],
       ["2-stage", p => stageOf(p[0]) === 2, css("--s2")],
       ["3-stage", p => stageOf(p[0]) === 3, css("--s3")]];
  const traces = groups.map(([name, keep, color]) => {
    const g = pts.filter(keep);
    return { type: "scattergl", mode: "markers", name: `${name} (n=${g.length})`,
      x: g.map(p => p[2]), y: g.map(p => p[3]),
      marker: { size: 8, color, line: { width: 1, color: css("--bg") } },
      text: g.map(p => `<b>${p[0]} #${p[1]}</b><br>predicted ${fmt(p[2])}` +
        `<br>measured ${fmt(p[3])}<br>error ${p[4] >= 0 ? "+" : ""}` +
        `${p[4].toFixed(m.unit === "V" ? 3 : 1)} ${m.unit}` +
        `<br><br>${D.variants[p[0] + "#" + p[1]] || ""}`),
      hovertemplate: "%{text}<extra></extra>" };
  });
  const all = pts.flatMap(p => [p[2], p[3]]).filter(v => !m.log || v > 0);
  const lo = Math.min(...all), hi = Math.max(...all);
  const axis = title => ({ title, type: m.log ? "log" : "linear",
    gridcolor: css("--grid"), zerolinecolor: css("--grid"), color: css("--ink2") });
  Plotly.react("plot", traces, {
    paper_bgcolor: css("--bg"), plot_bgcolor: css("--bg"),
    font: { color: css("--ink"), family: "system-ui, sans-serif" },
    margin: { t: 20, r: 20, b: 60, l: 70 }, hovermode: "closest",
    legend: { orientation: "h", y: 1.06 },
    xaxis: axis(`Predicted ${m.label}`), yaxis: axis(`Measured ${m.label}`),
    shapes: pts.length ? [{ type: "line", x0: lo, y0: lo, x1: hi, y1: hi,
      line: { color: css("--ink2"), dash: "dash", width: 1 } }] : [],
  }, { responsive: true, displaylogo: false });
}
metricSel.onchange = templateSel.onchange = draw;
matchMedia("(prefers-color-scheme: dark)").addEventListener("change", draw);
draw();
</script>
</body>
</html>
"""


def render(results_dir: Path = RESULTS_DIR, tables: Path = TABLES,
           explorer: Path | None = EXPLORER, run_info: Path = RUN_INFO,
           docs: Path = DOCS, profile: Profile | None = None) -> None:
    """Rebuild the tables, figures and explorer from the checked-in CSVs.

    ``docs`` is the directory of the page that includes ``tables``; figure
    paths are written relative to it.  ``explorer`` ``None`` writes none.
    """
    profile = profile or OPAMP
    rows = load_rows(results_dir, profile.metrics)
    info = json.loads(run_info.read_text(encoding="utf-8"))
    fig_dir = results_dir.parent
    render_figures(rows, fig_dir, profile.metrics)
    tables.write_text(render_tables(rows, info,
                                    fig_dir.relative_to(docs).as_posix(), profile), encoding="utf-8")
    if explorer is not None:
        explorer.parent.mkdir(parents=True, exist_ok=True)
        explorer.write_text(render_explorer(rows, info), encoding="utf-8")
    print(f"wrote {tables}, {len(profile.metrics)} figures"
          f"{f' and {explorer}' if explorer else ''} ({len(rows)} circuits)")


@dataclass(frozen=True)
class Profile:
    """What differs between the circuit types' samples and sections.

    :param name: the circuit type (``"opamp"``, ``"ldo"``).
    :param metrics: key → (label, error unit, error form).
    :param spec: the spec file, relative to the repository root.
    :param load_spec: reads that spec.
    :param data_dir: where the results, ``run.json``, figures and tables live.
    :param evaluate: sizes and measures one circuit:
        ``(template, index, netlist, variants, circuit, topology, tech, spec)``
        → CSV row.
    :param outcomes: the outcomes a row can have.
    :param coverage_columns: the coverage table's columns, ``(key, header)``.
    :param coverage_widths: their ``:widths:``, the template column first.
    :param intro: the "Run" and "Which pairs count" prose, from ``run.json``.
    :param heading: the underline character of the generated headings.
    :param label_prefix: the prefix of the per-metric reference labels.
    :param summary_title: the summary section's title.
    :param metric_heading_prefix: prefixed to each per-metric heading.
    :param explorer: the interactive explorer page, or ``None`` for none.
    :param flag: the command-line flag that selects it (``""`` for the default).
    :param templates: which of the circuit type's templates the sample
        covers, as a test on a template; every one by default.
    """
    name: str
    metrics: dict
    spec: str
    load_spec: Callable
    data_dir: Path
    evaluate: Callable
    outcomes: tuple[str, ...]
    coverage_columns: tuple[tuple[str, str], ...]
    coverage_widths: str
    intro: Callable[[dict], list[str]]
    heading: str
    label_prefix: str
    summary_title: str
    metric_heading_prefix: str
    explorer: Path | None
    flag: str
    templates: Callable[[object], bool] = lambda template: True

    @property
    def tables(self) -> Path:
        """The generated tables include file."""
        return self.data_dir / "tables.inc"


def _template_is_highpass(template) -> bool:
    """Whether a filter template builds high-pass filters.

    :param template: a filter topology template.
    :returns: the filter sizer's own answer.
    """
    from circuitgenome.sizer.filter.network import template_is_highpass
    return template_is_highpass(template)


def _load_opamp_spec(path):
    from circuitgenome.sizer import load_spec
    return load_spec(path)


def _load_ldo_spec(path):
    from circuitgenome.sizer.ldo import load_ldo_spec
    return load_ldo_spec(path)


def _load_comparator_spec(path):
    from circuitgenome.sizer.comparator import load_comparator_spec
    return load_comparator_spec(path)


def _load_vco_spec(path):
    from circuitgenome.sizer.vco import load_vco_spec
    return load_vco_spec(path)


def _load_filter_spec(path):
    from circuitgenome.sizer.filter import load_filter_spec
    return load_filter_spec(path)


def _load_bandgap_spec(path):
    from circuitgenome.sizer.bandgap import load_bandgap_spec
    return load_bandgap_spec(path)


def _load_charge_pump_spec(path):
    from circuitgenome.sizer.charge_pump import load_charge_pump_spec
    return load_charge_pump_spec(path)


def _load_sample_hold_spec(path):
    from circuitgenome.sizer.sample_hold import load_sample_hold_spec
    return load_sample_hold_spec(path)


OPAMP = Profile(
    name="opamp", metrics=METRICS, spec=SPEC, load_spec=_load_opamp_spec,
    data_dir=DATA_DIR,
    evaluate=lambda t, i, text, v, circuit, topology, tech, spec:
        _evaluate(t, i, text, v, topology, tech, spec),
    outcomes=OUTCOMES,
    coverage_columns=(("sampled", "Sampled"), ("sizing_failed", "Sizing failed"),
                      ("bias_infeasible_sizer", "Bias-infeasible (sizer)"),
                      ("bias_infeasible_spice", "Bias-infeasible (SPICE .op)"),
                      ("error", "Error"), ("simulated", "Simulated"),
                      ("no_predicted_gain", "No predicted gain"),
                      ("above_ceiling", "Gain above open-loop ceiling")),
    coverage_widths="28 8 8 9 9 6 8 8 9", intro=_opamp_intro, heading="-",
    label_prefix="pe-", summary_title="Summary", metric_heading_prefix="",
    explorer=EXPLORER, flag="")

LDO = Profile(
    name="ldo", metrics=LDO_METRICS, spec="examples/ldo_specs/spec_gf180.yaml",
    load_spec=_load_ldo_spec, data_dir=DATA_DIR / "ldo",
    evaluate=lambda t, i, text, v, circuit, topology, tech, spec:
        _evaluate_ldo(t, i, text, v, circuit, tech, spec),
    outcomes=LDO_OUTCOMES,
    coverage_columns=(("sampled", "Sampled"), ("sizing_failed", "Sizing failed"),
                      ("bias_infeasible_sizer", "Bias-infeasible (sizer)"),
                      ("error", "Error"), ("simulated", "Simulated")),
    coverage_widths="30 12 12 16 10 12", intro=_ldo_intro, heading="~",
    label_prefix="pe-ldo-", summary_title="LDO summary",
    metric_heading_prefix="LDO ", explorer=None, flag=" --type ldo")

COMPARATOR = Profile(
    name="comparator", metrics=COMPARATOR_METRICS,
    spec="examples/comparator_specs/spec_gf180.yaml",
    load_spec=_load_comparator_spec, data_dir=DATA_DIR / "comparator",
    evaluate=lambda t, i, text, v, circuit, topology, tech, spec:
        _evaluate_comparator(t, i, text, v, circuit, tech, spec),
    outcomes=COMPARATOR_OUTCOMES,
    coverage_columns=(("sampled", "Sampled"), ("sizing_failed", "Sizing failed"),
                      ("bias_infeasible_sizer", "Bias-infeasible (sizer)"),
                      ("error", "Error"), ("wrong_decisions", "Decided wrong"),
                      ("simulated", "Simulated")),
    coverage_widths="30 10 10 14 8 10 10", intro=_comparator_intro, heading="~",
    label_prefix="pe-cmp-", summary_title="Comparator summary",
    metric_heading_prefix="Comparator ", explorer=None, flag=" --type comparator")

VCO = Profile(
    name="vco", metrics=VCO_METRICS, spec="examples/vco_specs/spec_gf180.yaml",
    load_spec=_load_vco_spec, data_dir=DATA_DIR / "vco",
    evaluate=lambda t, i, text, v, circuit, topology, tech, spec:
        _evaluate_vco(t, i, text, v, circuit, tech, spec),
    outcomes=VCO_OUTCOMES,
    coverage_columns=(("sampled", "Sampled"), ("sizing_failed", "Sizing failed"),
                      ("bias_infeasible_sizer", "Bias-infeasible (sizer)"),
                      ("error", "Error"), ("not_oscillating", "No full swing"),
                      ("simulated", "Simulated")),
    coverage_widths="30 10 10 14 8 10 10", intro=_vco_intro, heading="~",
    label_prefix="pe-vco-", summary_title="VCO summary",
    metric_heading_prefix="VCO ", explorer=None, flag=" --type vco")

FILTER = Profile(
    name="filter", metrics=FILTER_METRICS, spec="examples/filter_specs/spec_gf180.yaml",
    load_spec=_load_filter_spec, data_dir=DATA_DIR / "filter",
    evaluate=lambda t, i, text, v, circuit, topology, tech, spec:
        _evaluate_filter(t, i, text, v, circuit, tech, spec),
    outcomes=FILTER_OUTCOMES,
    coverage_columns=(("sampled", "Sampled"), ("sizing_failed", "Sizing failed"),
                      ("bias_infeasible_sizer", "Bias-infeasible (sizer)"),
                      ("error", "Error"), ("simulated", "Simulated")),
    coverage_widths="30 12 12 16 10 12", intro=_filter_intro, heading="~",
    label_prefix="pe-filter-", summary_title="Filter summary",
    metric_heading_prefix="Filter ", explorer=None, flag=" --type filter",
    templates=lambda template: not _template_is_highpass(template))

BANDGAP = Profile(
    name="bandgap", metrics=BANDGAP_METRICS, spec="examples/bandgap_specs/spec_gf180.yaml",
    load_spec=_load_bandgap_spec, data_dir=DATA_DIR / "bandgap",
    evaluate=lambda t, i, text, v, circuit, topology, tech, spec:
        _evaluate_bandgap(t, i, text, v, circuit, tech, spec),
    outcomes=BANDGAP_OUTCOMES,
    coverage_columns=(("sampled", "Sampled"), ("sizing_failed", "Sizing failed"),
                      ("error", "Error"), ("no_startup", "Did not start"),
                      ("simulated", "Simulated")),
    coverage_widths="30 12 12 10 12 12", intro=_bandgap_intro, heading="~",
    label_prefix="pe-bandgap-", summary_title="Bandgap summary",
    metric_heading_prefix="Bandgap ", explorer=None, flag=" --type bandgap")

CHARGE_PUMP = Profile(
    name="charge_pump", metrics=CHARGE_PUMP_METRICS,
    spec="examples/charge_pump_specs/spec_gf180.yaml",
    load_spec=_load_charge_pump_spec, data_dir=DATA_DIR / "charge_pump",
    evaluate=lambda t, i, text, v, circuit, topology, tech, spec:
        _evaluate_charge_pump(t, i, text, v, circuit, tech, spec),
    outcomes=CHARGE_PUMP_OUTCOMES,
    coverage_columns=(("sampled", "Sampled"), ("sizing_failed", "Sizing failed"),
                      ("bias_infeasible_sizer", "Bias-infeasible (sizer)"),
                      ("error", "Error"), ("simulated", "Simulated")),
    coverage_widths="30 12 12 16 10 12", intro=_charge_pump_intro, heading="~",
    label_prefix="pe-cp-", summary_title="Charge pump summary",
    metric_heading_prefix="Charge pump ", explorer=None, flag=" --type charge_pump")

SAMPLE_HOLD = Profile(
    name="sample_hold", metrics=SAMPLE_HOLD_METRICS,
    spec="examples/sample_hold_specs/spec_gf180.yaml",
    load_spec=_load_sample_hold_spec, data_dir=DATA_DIR / "sample_hold",
    evaluate=lambda t, i, text, v, circuit, topology, tech, spec:
        _evaluate_sample_hold(t, i, text, v, circuit, tech, spec),
    outcomes=SAMPLE_HOLD_OUTCOMES,
    coverage_columns=(("sampled", "Sampled"), ("sizing_failed", "Sizing failed"),
                      ("bias_infeasible_sizer", "Bias-infeasible (sizer)"),
                      ("error", "Error"), ("simulated", "Simulated")),
    coverage_widths="30 12 12 16 10 12", intro=_sample_hold_intro, heading="~",
    label_prefix="pe-sh-", summary_title="Sample-and-hold summary",
    metric_heading_prefix="Sample-and-hold ", explorer=None, flag=" --type sample_hold")

#: The profiles by circuit type.
#: The LDOs again, at the capacitor-less benchmark (#396).
LDO_CAPLESS = replace(
    LDO, spec="examples/ldo_specs/spec_gf180_capless.yaml",
    data_dir=DATA_DIR / "ldo_capless", intro=_ldo_capless_intro,
    label_prefix="pe-ldo-capless-", summary_title="Capacitor-less LDO summary",
    metric_heading_prefix="Capacitor-less LDO ", flag=" --type ldo-capless")

#: The high-pass filter templates, at the high-pass benchmark (#546).  The
#: low-pass benchmark's sample leaves them out, and this one the low-pass
#: templates: the sizer turns away a template of the other response.
FILTER_HIGHPASS = replace(
    FILTER, spec="examples/filter_specs/spec_gf180_highpass.yaml",
    data_dir=DATA_DIR / "filter_highpass", intro=_filter_highpass_intro,
    label_prefix="pe-filter-highpass-", summary_title="High-pass filter summary",
    metric_heading_prefix="High-pass filter ", flag=" --type filter-highpass",
    templates=lambda template: _template_is_highpass(template))

PROFILES: dict[str, Profile] = {
    **{p.name: p for p in (OPAMP, LDO, COMPARATOR, VCO, FILTER, BANDGAP, CHARGE_PUMP,
                           SAMPLE_HOLD)},
    "ldo-capless": LDO_CAPLESS, "filter-highpass": FILTER_HIGHPASS}


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    run_p = sub.add_parser("run", help="size and simulate the sample (hours)")
    run_p.add_argument("--template", action="append", dest="templates",
                       help="only this template (repeatable); default all")
    run_p.add_argument("--n", type=int, default=N_PER_TEMPLATE,
                       help=f"circuits per template (default {N_PER_TEMPLATE})")
    run_p.add_argument("--seed", type=int, default=SEED,
                       help=f"sampling seed (default {SEED})")
    render_p = sub.add_parser("render", help="rebuild the docs tables from the CSVs (seconds)")
    for p in (run_p, render_p):
        p.add_argument("--type", choices=list(PROFILES), default="opamp",
                       dest="circuit_type", help="circuit type (default: opamp)")
    args = parser.parse_args(argv)
    profile = PROFILES[args.circuit_type]
    if args.command == "run":
        run(args.templates, args.n, args.seed, profile)
    else:
        data = profile.data_dir
        render(data / "results", profile.tables, profile.explorer, data / "run.json",
               DOCS, profile)


if __name__ == "__main__":
    main()
