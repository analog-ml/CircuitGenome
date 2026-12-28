"""The analytical sizing flow page (``docs/theory/sizing_flow.rst``) against the code.

The page works two examples by hand, one per example spec under
``examples/``.  These tests size the same circuits and compare the numbers the
page quotes.
"""
import dataclasses
import re
from pathlib import Path

import pytest

from circuitgenome.recognizer import assign_slots, parse, recognize
from circuitgenome.sizer import load_tech, size_circuit
from circuitgenome.sizer.devices.square_law_model import SquareLawModel
from circuitgenome.sizer.opamp.gmid.structure import analyze_circuit
from circuitgenome.sizer.opamp.loader import load_spec
from circuitgenome.sizer.opamp.physics.plan import requirements
from circuitgenome.sizer.opamp.physics.plan.currents import assign_currents
from circuitgenome.synthesizer.netlist import to_flat_spice

from tests.synthesized import make_circuit

REPO = Path(__file__).resolve().parents[1]
PAGE = (REPO / "docs" / "theory" / "sizing_flow.rst").read_text(encoding="utf-8")
#: The first stage both worked examples use: a PMOS pair into an NMOS mirror load.
MIRROR_LOADED = {"input_pair": "differential_pair_pmos", "load": "active_load_nmos"}
#: A row of the page's sized-example table: metric, sized value, spec, margin.
TABLE_ROW = re.compile(r"\* - (.+)\n +- (.+)\n +- (.+)\n +- (.+)\n")
#: How the sized-example table shows each metric: its row label, the factor
#: from the metric's SI unit to the unit shown, and that unit.
SHOWN_METRICS = {
    "gain_db": ("Open-loop gain", 1.0, " dB"),
    "gbw_hz": ("GBW", 1e-6, " MHz"),
    "phase_margin_deg": ("Phase margin", 1.0, "°"),
    "slew_rate_vps": ("Slew rate", 1e-6, " V/µs"),
    "power_w": ("Quiescent power", 1e3, " mW"),
    "output_swing_max_v": ("Output swing max", 1.0, " V"),
    "output_swing_min_v": ("Output swing min", 1.0, " V"),
}


def _example(topology_name: str, spec_folder: str, **spec_changes):
    """One of the page's worked examples, ready to plan or size.

    :param topology_name: the template the example's circuit is built from.
    :param spec_folder: the folder under ``examples/`` with its ``spec_generic.yaml``.
    :param spec_changes: spec fields to replace, by name.
    :returns: ``(sizer arguments, spec)``: the arguments are those
        :func:`~circuitgenome.sizer.opamp.sizer.size_circuit` takes before the spec.
    """
    variants = dict(MIRROR_LOADED)
    if topology_name.startswith("two_stage"):
        variants.update(compensation="miller_cap", second_stage="common_source_nmos")
    topology, circuit = make_circuit(topology_name, variants)
    parsed = parse(to_flat_spice(circuit))
    recognized = recognize(parsed)
    spec = load_spec(REPO / "examples" / spec_folder / "spec_generic.yaml")
    return ((parsed, recognized, assign_slots(recognized, topology), topology,
             load_tech("generic")), dataclasses.replace(spec, **spec_changes))


def _plan(sizer_arguments, spec) -> requirements.Requirements:
    """The gm targets and caps the square-law sizer plans for an example.

    :param sizer_arguments: the first value :func:`_example` returns.
    :param spec: the performance targets and bias.
    :returns: the plan, before any re-plan on the sized circuit.
    """
    *_, fbr_result, topology, tech = sizer_arguments
    view = analyze_circuit(fbr_result, topology)
    currents = assign_currents(view, spec, tech)
    return requirements.compute_requirements(
        view.slot_transistors, view.all_transistors, tech, spec, SquareLawModel(tech),
        currents.gd_load_r, compensation=view.compensation)


def test_docs_sizing_flow_two_stage_plan_is_the_one_the_steps_derive():
    """Steps 2 to 5 of the page arrive at the Cc and the gm targets the sizer plans."""
    sizer_arguments, spec = _example("two_stage_opamp_single_ended", "two_stage_se_specs")
    plan = _plan(sizer_arguments, spec)
    assert requirements._CC_STABILITY_RATIO == 0.25
    assert r"\frac{C_L}{4}" in PAGE
    assert f"= {plan.cc_pf:.3f}\\;\\text{{pF}}" in PAGE                      # Step 2
    gm1_ua, gm2_ua = (plan.gm_req_map[ref] * 1e6
                      for ref in ("m1_input_pair", "mn1_second_stage"))
    assert f"= {gm1_ua:.2f}\\;\\mu\\text{{A/V}}" in PAGE                     # Step 3
    assert f"= {gm2_ua:.0f}\\;\\mu\\text{{A/V}}" in PAGE                     # Step 4
    assert f"max({gm2_ua:.0f}, 630) = **{gm2_ua:.0f} µA/V**" in PAGE         # Step 5
    assert plan.warnings == []


def test_docs_sizing_flow_sized_example_table_is_what_the_sizer_returns():
    """The page's sized-example table is the sizer's result for the example
    spec, which that circuit meets in full."""
    sizer_arguments, spec = _example("two_stage_opamp_single_ended", "two_stage_se_specs")
    result = size_circuit(*sizer_arguments, spec)
    assert result.solver_status == "OPTIMAL" and result.warnings == []
    assert all(result.margins[key] >= 0 for key in SHOWN_METRICS)

    section = PAGE[PAGE.index(".. _sizing-flow-example-sized:"):]
    rows = {row[0]: row for row in TABLE_ROW.findall(section[:section.index("\n----\n")])}
    for key, (label, scale, unit) in SHOWN_METRICS.items():
        _label, sized, _spec, margin = rows[label]
        assert sized == f"{result.metrics[key] * scale:.2f}{unit}", label
        assert margin == f"{result.margins[key] * scale:+.2f}{unit}", label

    assert f"= {result.capacitors['c1_compensation'] * 1e12:.2f} pF" in section
    input_device, second_stage = (result.transistors[ref]
                                  for ref in ("m1_input_pair", "mn1_second_stage"))
    assert f"W/L = {input_device.w_um:g} µm / {input_device.l_um:g} µm" in section
    assert f"NMOS at {second_stage.w_um:g} µm / {second_stage.l_um:g} µm" in section


def test_docs_sizing_flow_missed_slew_rate_still_solves_optimal():
    """At the second-stage current ratio the page names, the example misses its
    slew rate by the share the page quotes, and the solver still says OPTIMAL."""
    sizer_arguments, spec = _example("two_stage_opamp_single_ended", "two_stage_se_specs",
                                     second_stage_current_ratio=2.5)
    result = size_circuit(*sizer_arguments, spec)
    assert result.solver_status == "OPTIMAL"
    assert result.margins["slew_rate_vps"] < 0
    slew = result.metrics["slew_rate_vps"]
    shortfall = 1.0 - slew / spec.slew_rate_min_vps
    assert f"= {slew * 1e-6:.2f} V/µs, {shortfall * 100:.0f} % short" in PAGE


def test_docs_sizing_flow_three_stage_plan_is_the_one_the_example_derives():
    """The three-stage numerical example arrives at the caps and gm targets the
    sizer plans for a nested-Miller circuit, which meets the example spec."""
    sizer_arguments, spec = _example("three_stage_opamp_nmc_single_ended",
                                     "three_stage_se_specs")
    plan = _plan(sizer_arguments, spec)
    assert f"= {plan.cc_pf:.3f}\\,\\text{{pF}}" in PAGE                      # steps 1 and 2
    assert plan.cc2_pf == pytest.approx(plan.cc_pf)
    gm2_ua, gm3_ua = (plan.gm_req_map[ref] * 1e6
                      for ref in ("mn1_second_stage", "mn1_third_stage"))
    assert f"= {gm2_ua:.1f}\\,\\mu\\text{{A/V}}" in PAGE                     # step 5
    assert f"g_{{m3,\\text{{req}}}} = {gm3_ua:.0f}\\,\\mu\\text{{A/V}}" in PAGE   # step 9

    result = size_circuit(*sizer_arguments, spec)
    assert all(margin >= 0 for margin in result.margins.values() if margin is not None)
