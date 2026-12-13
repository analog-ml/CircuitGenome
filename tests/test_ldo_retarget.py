"""The retarget loop on an LDO (``sizer/ldo/retarget.py``, issue #401).

``retarget_ldo`` runs the loop of ``sizer/opamp/retarget.py`` with the LDO's
metric table, sizer and benches.  Most tests swap the sizer and the benches
for fakes: the fake sizer predicts every steerable metric exactly at the
target it is given, and the fake bench measures each prediction off by a gap
the test chooses.  The last ones run ngspice on the LDO benchmark.
"""
from __future__ import annotations

from dataclasses import replace

import pytest

from circuitgenome.designer.designer import _evaluate_ldo
from circuitgenome.sizer import SizingResult, TransistorSizing
from circuitgenome.sizer.ldo import (
    LDO_METRICS,
    load_ldo_spec,
    retarget_ldo,
    simulate_ldo,
    size_ldo,
)
from circuitgenome.sizer.opamp.retarget import GUARD_BAND
from circuitgenome.sizer.spice.ngspice import ngspice_available
from circuitgenome.synthesizer import to_flat_spice
from tests.test_ldo_sizer import SPEC as OPERATING_POINT
from tests.test_ldo_sizer import _circuit, _tech

#: The benchmark's bounds on the test operating point.
SPEC = replace(OPERATING_POINT, phase_margin_min_deg=45.0, iq_max_a=200e-6, psrr_min_db=40.0)

#: The device a fake sizing holds, so it counts as sized.
DEVICE = TransistorSizing(ref="m1", w_um=1.0, l_um=1.0, ids_a=1e-6, vgs_v=0.7, vds_sat_v=0.1)

#: The unbuffered LDO whose error amplifier has a degenerated NMOS pair, a
#: mirror load and a resistor tail: on the benchmark it misses only the phase
#: margin.
NEAR_MISS = ("differential_pair_nmos_degenerated", "active_load_pmos", "resistor_tail_gnd")


def _sizing(spec, **changes) -> SizingResult:
    """A fake sizing that predicts every steerable metric at its target.

    :param spec: the spec the sizer was given.
    :param changes: fields of the sizing to set otherwise.
    :returns: the sizing; one resistor per target, valued at the target, so a
        moved target makes a new circuit.  It predicts 60 dB of PSRR, which
        the sizer does not steer on.
    """
    predicted = {m.key: getattr(spec, m.spec_field) for m in LDO_METRICS
                 if m.retarget_scale and getattr(spec, m.spec_field) is not None}
    fields = dict(transistors={"m1": DEVICE},
                  resistors={f"r_{key}": value for key, value in predicted.items()},
                  capacitors={}, metrics={**predicted, "psrr_db": 60.0}, margins={},
                  solver_status="GMID")
    return SizingResult(**{**fields, **changes})


def _measuring(**offset):
    """A fake bench that measures each prediction off by a constant.

    :param offset: metric key -> what is added to the prediction.
    :returns: the bench, with the signature of ``simulate_ldo``.
    """
    def simulate(netlist_text, sizing, tech, spec):
        return {key: value + offset.get(key, 0.0) for key, value in sizing.metrics.items()}
    return simulate


def _run(monkeypatch, simulate, size=_sizing):
    """Run the loop from the fake sizing at :data:`SPEC`.

    :param monkeypatch: pytest's fixture, to swap in the fake sizer.
    :param simulate: the fake bench.
    :param size: the fake sizer.
    :returns: ``(result, specs)``: the loop's result and the spec of every
        re-sizing, in order.
    """
    specs = []

    def fake_size(circuit, tech, spec):
        specs.append(spec)
        return size(spec)
    monkeypatch.setattr("circuitgenome.sizer.ldo.retarget.size_ldo", fake_size)
    start = _sizing(SPEC)
    result = retarget_ldo(None, None, SPEC, "", start, simulate("", start, None, SPEC), 3,
                          simulate=simulate)
    return result, specs


def test_the_sizer_steers_on_four_ldo_targets():
    assert {m.spec_field: m.retarget_scale for m in LDO_METRICS if m.retarget_scale} == {
        "dropout_max_v": "additive", "loop_gain_min_db": "additive",
        "phase_margin_min_deg": "additive", "iq_max_a": "ratio"}


def test_a_short_phase_margin_raises_its_floor(monkeypatch):
    """Measured 3° under the prediction: the floor rises by the shortfall and
    the guard band, and the next round clears the spec by the guard band."""
    result, specs = _run(monkeypatch, _measuring(phase_margin_deg=-3.0))
    assert (result.stop, result.round, len(specs)) == ("met", 1, 1)
    assert specs[0].phase_margin_min_deg == pytest.approx(45.0 * (1 + GUARD_BAND) + 3.0)
    assert specs[0].iq_max_a == SPEC.iq_max_a          # a met target stays
    assert result.trace[-1].margins["phase_margin_deg"] == pytest.approx(GUARD_BAND)


def test_missed_ceilings_are_lowered(monkeypatch):
    """The dropout by the shortfall, the quiescent current by its ratio."""
    result, specs = _run(monkeypatch, _measuring(dropout_v=0.05, iq_a=4e-6))
    assert (result.stop, result.round) == ("met", 1)
    assert specs[0].dropout_max_v == pytest.approx(0.3 * (1 - GUARD_BAND) - 0.05)
    assert specs[0].iq_max_a == pytest.approx(200e-6 * 196e-6 / 204e-6)


def test_a_miss_the_sizer_does_not_steer_on_skips_the_loop(monkeypatch):
    result, specs = _run(monkeypatch, _measuring(phase_margin_deg=-3.0, psrr_db=-25.0))
    assert (result.stop, result.round, specs) == ("skipped", 0, [])


def test_a_resized_ldo_the_sizer_cannot_bias_ends_the_loop(monkeypatch):
    """The sizer's own verdict is the LDO's bias gate; its first warning is
    the reason, and the start comes back."""
    def infeasible(spec):
        return _sizing(spec, bias_feasible=False,
                       warnings=["the error amplifier's output stops short"])
    result, _ = _run(monkeypatch, _measuring(phase_margin_deg=-3.0), size=infeasible)
    assert (result.stop, result.round) == ("not bias-sound", 0)
    assert result.trace[-1].problem == "the error amplifier's output stops short"


def test_a_dropout_target_the_technology_cannot_reach_ends_the_loop(monkeypatch):
    def unreachable(spec):
        raise ValueError("below what gf180mcu's gm/Id table reaches")
    result, _ = _run(monkeypatch, _measuring(dropout_v=0.05), size=unreachable)
    assert (result.stop, result.round) == ("not bias-sound", 0)
    assert result.trace[-1].problem.startswith("re-sizing failed: ValueError: below what")


# --- on the LDO benchmark, in ngspice ---------------------------------------------

spice = pytest.mark.skipif(not ngspice_available(), reason="ngspice not installed")


def _benchmark():
    return load_ldo_spec("examples/ldo_specs/spec_gf180.yaml")


@pytest.mark.spice
@spice
def test_docs_retarget_loop_ldo_example():
    """``docs/theory/retarget_loop.rst``: the benchmark LDO that measures
    44.0° against a 45° floor is asked for 46.9°, and measures 46.5°; its
    bias current goes from 36.5 µA to 40.2 µA."""
    spec, circuit = _benchmark(), _circuit(*NEAR_MISS)
    start = size_ldo(circuit, _tech(), spec)
    text = to_flat_spice(circuit)
    loop = retarget_ldo(circuit, _tech(), spec, text, start,
                        simulate_ldo(text, start, _tech(), spec), 3)
    assert (loop.stop, loop.round) == ("met", 1)
    assert [round(r.targets["phase_margin_min_deg"], 1) for r in loop.trace] == [45.0, 46.9]
    assert [round(r.measured["phase_margin_deg"], 1) for r in loop.trace] == [44.0, 46.5]
    assert round(start.metrics["phase_margin_deg"], 1) == 47.6
    assert [round(s.ibias_a * 1e6, 1) for s in (start, loop.sizing)] == [36.5, 40.2]
    assert round(45.0 * (1 + GUARD_BAND), 1) == 45.9


@pytest.mark.spice
@spice
def test_the_designer_accepts_an_ldo_only_after_retargeting():
    spec, circuit = _benchmark(), _circuit(*NEAR_MISS)
    item = (1, to_flat_spice(circuit, name="circuit_0001"), {}, circuit)
    first = _evaluate_ldo(item, None, _tech(), spec)
    assert first.stage == "spec_failed" and first.detail == "missed spec(s): phase_margin_deg"
    retargeted = _evaluate_ldo(item, None, _tech(), spec, retarget_rounds=3)
    assert (retargeted.stage, retargeted.retarget_rounds) == ("accepted", 1)
    assert retargeted.ibias_a > spec.ibias
