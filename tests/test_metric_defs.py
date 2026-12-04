"""Tests for the table of metric definitions (``sizer/models.py``): one row per
metric, read by the sizer, the SPICE check, the designer and the CLI (#347)."""
import dataclasses

from circuitgenome.sizer import OPAMP_METRIC, OPAMP_METRICS, MetricDef, SizingSpec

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
    from circuitgenome.sizer.physics.evaluate.metrics import evaluate_metrics
    from circuitgenome.sizer.physics.extract.stage_chain import Stage, StageChain
    chain = StageChain(stages=(Stage(gm=1e-4, rout=1e6, ids=1e-5),
                               Stage(gm=1e-3, rout=1e5, ids=5e-5)), cc_pf=1.0)
    metrics, margins = evaluate_metrics(chain, _SPEC, supply_currents=(1e-4,))
    assert set(metrics) <= set(OPAMP_METRIC)
    assert margins == {key: OPAMP_METRIC[key].margin(metrics[key], _SPEC)
                       for key in ("gbw_hz", "power_w")}


def test_the_designer_checks_every_metric_in_report_order():
    """The designer's table is the metric table's, row for row (it was a
    second copy before)."""
    from circuitgenome.designer.designer import _MEASURED_SPECS
    assert list(_MEASURED_SPECS.items()) == [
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
