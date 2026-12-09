"""Tests for the table of metric definitions (``sizer/opamp/models.py``): one row per
metric, read by the sizer, the SPICE check, the designer and the CLI (#347)."""
import dataclasses

import pytest

from circuitgenome.sizer import (
    OPAMP_METRIC, OPAMP_METRICS, MetricDef, SizingSpec, normalized_margins)

_SPEC = SizingSpec(vdd=3.3, vss=0.0, ibias=1e-5, cl=1e-12,
                   gbw_min_hz=1e6, power_max_w=1e-3)


def test_every_metric_names_a_spec_field_and_has_its_own_key():
    spec_fields = {f.name for f in dataclasses.fields(SizingSpec)}
    assert all(m.spec_field in spec_fields for m in OPAMP_METRICS)
    assert len({m.key for m in OPAMP_METRICS}) == len(OPAMP_METRICS) == 9
    assert OPAMP_METRIC == {m.key: m for m in OPAMP_METRICS}


def test_margin_is_positive_when_the_spec_is_met():
    """A floor is cleared from above and a ceiling from below; a metric the
    spec does not constrain has no margin."""
    assert OPAMP_METRIC["gbw_hz"].margin(3e6, _SPEC) == 3e6 - 1e6
    assert OPAMP_METRIC["gbw_hz"].margin(4e5, _SPEC) < 0
    assert OPAMP_METRIC["power_w"].margin(4e-4, _SPEC) == 1e-3 - 4e-4
    assert OPAMP_METRIC["power_w"].margin(2e-3, _SPEC) < 0
    assert OPAMP_METRIC["gain_db"].margin(80.0, _SPEC) is None


def test_output_swing_floors_the_high_edge_and_caps_the_low_edge():
    """The output must reach at least ``output_swing_max_v`` and at most
    ``output_swing_min_v``."""
    assert OPAMP_METRIC["output_swing_max_v"].is_min
    assert not OPAMP_METRIC["output_swing_min_v"].is_min


def test_predicted_metrics_and_margins_use_the_table_keys():
    from circuitgenome.sizer.opamp.physics.evaluate.metrics import evaluate_metrics
    from circuitgenome.sizer.opamp.physics.extract.stage_chain import Stage, StageChain
    chain = StageChain(stages=(Stage(gm=1e-4, rout=1e6, ids=1e-5),
                               Stage(gm=1e-3, rout=1e5, ids=5e-5)), cc_pf=1.0)
    metrics, margins = evaluate_metrics(chain, _SPEC, supply_currents=(1e-4,))
    assert set(metrics) <= set(OPAMP_METRIC)
    assert margins == {key: OPAMP_METRIC[key].margin(metrics[key], _SPEC)
                       for key in ("gbw_hz", "power_w")}


def test_the_designer_checks_every_metric_in_report_order():
    """The designer judges an op-amp by the metric table itself, read from the
    op-amp's circuit-type record (it was a second copy before)."""
    from circuitgenome.designer.circuit_types import CIRCUIT_TYPES
    metrics = CIRCUIT_TYPES["opamp"].metrics
    assert metrics is OPAMP_METRICS
    assert [(m.key, (m.spec_field, m.is_min)) for m in metrics] == [
        ("gain_db", ("gain_min_db", True)),
        ("gbw_hz", ("gbw_min_hz", True)),
        ("phase_margin_deg", ("phase_margin_min_deg", True)),
        ("slew_rate_vps", ("slew_rate_min_vps", True)),
        ("power_w", ("power_max_w", False)),
        ("cmrr_db", ("cmrr_min_db", True)),
        ("psrr_db", ("psrr_min_db", True)),
        ("output_swing_max_v", ("output_swing_max_v", True)),
        ("output_swing_min_v", ("output_swing_min_v", False)),
    ]


def test_a_metric_shows_in_its_display_unit():
    gbw = OPAMP_METRIC["gbw_hz"]
    assert isinstance(gbw, MetricDef)
    assert (gbw.label, gbw.display_unit, 2.5e6 * gbw.display_scale) == ("GBW", "MHz", 2.5)
    assert OPAMP_METRIC["gain_db"].display_scale == 1.0


def test_the_sizer_steers_on_every_target_but_power_and_psrr():
    """The retarget loop may move these targets, each on its natural scale
    (issue #364); the sizer never reads ``power_max_w`` or ``psrr_min_db``."""
    assert {m.key: m.retarget_scale for m in OPAMP_METRICS} == {
        "gain_db": "additive", "gbw_hz": "ratio", "phase_margin_deg": "additive",
        "slew_rate_vps": "ratio", "power_w": None, "cmrr_db": "additive",
        "psrr_db": None, "output_swing_max_v": "additive",
        "output_swing_min_v": "additive",
    }


def test_normalized_margin_and_its_inverse():
    """A normalised margin is a fraction of the limit (of 1 for a zero
    limit), and ``value_at_margin`` undoes it on both sides of a spec."""
    spec = dataclasses.replace(_SPEC, output_swing_min_v=0.0)
    gbw, power = OPAMP_METRIC["gbw_hz"], OPAMP_METRIC["power_w"]
    swing_low = OPAMP_METRIC["output_swing_min_v"]
    assert gbw.normalized_margin(1.1e6, spec) == (1.1e6 - 1e6) / 1e6
    assert power.normalized_margin(0.8e-3, spec) == (1e-3 - 0.8e-3) / 1e-3
    assert swing_low.normalized_margin(0.1, spec) == -0.1
    assert OPAMP_METRIC["gain_db"].normalized_margin(80.0, spec) is None
    for metric in (gbw, power, swing_low):
        assert metric.normalized_margin(metric.value_at_margin(0.02, spec), spec) == \
            pytest.approx(0.02)


def test_normalized_margins_skip_what_was_not_measured_or_constrained():
    assert normalized_margins({"gbw_hz": 2e6, "power_w": None, "gain_db": 80.0},
                              _SPEC) == {"gbw_hz": 1.0}


def test_margin_rules_hold_for_any_circuit_types_table():
    """The toolbox rules read the spec fields a table names, so they judge an
    LDO's metrics as they judge an op-amp's."""
    from circuitgenome.sizer.ldo import LDO_METRICS, LdoSpec
    from circuitgenome.sizer.models import normalized_margins as margins
    from circuitgenome.sizer.models import worst_margin as worst
    spec = LdoSpec(vdd=3.3, vref=1.2, vout=1.8, iload_min=1e-5, iload_max=5e-3,
                   cl=1e-6, esr=0.1, ibias=2e-5, loop_gain_min_db=40, iq_max_a=1e-4)
    measured = {"loop_gain_db": 44.0, "iq_a": 1.2e-4, "psrr_db": 50.0}
    assert margins(measured, spec, LDO_METRICS) == pytest.approx(
        {"loop_gain_db": 0.1, "iq_a": -0.2})
    assert worst(measured, spec, LDO_METRICS) == pytest.approx(-0.2)
    assert worst({"loop_gain_db": 44.0}, spec, LDO_METRICS) == float("-inf")
