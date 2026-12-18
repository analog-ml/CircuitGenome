"""Tests for scripts/gen_spec_sweep.py — the fast, SPICE-free parts.

The ``run`` command itself (hours of ngspice) is exercised by regenerating
the docs page, not here.
"""
import csv
import importlib.util
import json
from pathlib import Path

import pytest

_TOOL = Path(__file__).resolve().parent.parent / "scripts" / "gen_spec_sweep.py"
_spec = importlib.util.spec_from_file_location("gen_spec_sweep", _TOOL)
sw = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sw)


def _row(spec="standard", template="one_stage_opamp", index=1,
         stage="accepted", detail="", meas=None):
    row = {"spec": spec, "template": template, "index": index,
           "variants": "load=x", "stage": stage, "detail": detail,
           "seconds": 1.0}
    for k in sw.METRICS:
        row[f"meas_{k}"] = (meas or {}).get(k)
    return row


def test_every_spec_builds_a_sizing_spec():
    """A typo'd field in specs.yaml would only surface hours into a run."""
    from circuitgenome.sizer import SizingSpec

    specs = sw.load_specs()
    assert len(specs) == 14
    for fields in specs.values():
        spec = SizingSpec(**fields)
        assert spec.vdd == 3.3 and spec.gain_min_db and spec.power_max_w
    assert specs["standard"]["ibias"] == 20e-6
    assert specs["wideband_100ua"]["ibias"] == 100e-6  # an entry overrides


def test_evaluate_reads_the_designer_outcome_without_error(monkeypatch):
    """``_evaluate`` flattens the designer's outcome; a renamed field would
    silently empty the whole sweep."""
    import circuitgenome.designer.designer as designer
    from circuitgenome.sizer import SizingSpec, load_tech
    from circuitgenome.synthesizer import enumerate_circuits, to_flat_spice
    from circuitgenome.synthesizer.loader import load_modules, load_topologies

    monkeypatch.setattr(designer, "bias_verdict", lambda *a: (True, ""))
    monkeypatch.setattr(designer, "simulate_metrics",
                        lambda *a: {"gain_db": 1.0, "power_w": 1e-4})
    topology = next(t for t in load_topologies() if t.name == "one_stage_opamp")
    circuit = next(enumerate_circuits(topology, load_modules()))
    row = sw._evaluate(1, to_flat_spice(circuit, name="c1"), {"load": "x"},
                       topology, load_tech(sw.TECH),
                       SizingSpec(**sw.load_specs()["standard"]))
    assert row["stage"] in sw.STAGES and row["stage"] != "errors", row["detail"]
    assert set(sw.COLUMNS) <= set(row)


@pytest.mark.parametrize("stage, detail, expected", [
    ("spec_failed", "missed spec(s): cmrr_db, gbw_hz", ["cmrr_db", "gbw_hz"]),
    ("spec_failed", "analytic gain_db 41.0 < spec 55.0 - 3 tolerance — SPICE "
                    "skipped", ["gain_db"]),
    ("accepted", "", []),
    ("unverified", "constrained spec(s) not SPICE-measurable: psrr_min_db", []),
])
def test_missed_metrics_reads_the_designer_detail(stage, detail, expected):
    assert sw.missed_metrics(_row(stage=stage, detail=detail)) == expected


def test_missed_metrics_matches_the_designer_wording():
    """The parse depends on the designer's detail strings; pin them."""
    designer = (Path(sw.ROOT) / "circuitgenome/designer/designer.py").read_text(encoding="utf-8")
    gate = (Path(sw.ROOT) / "circuitgenome/sizer/opamp/models.py").read_text(encoding="utf-8")
    assert '"missed spec(s): "' in designer
    assert f'f"{sw.ANALYTIC_GAIN_GATE} {{' in gate


def test_render_writes_tables_and_figures(tmp_path):
    pytest.importorskip("matplotlib")
    results = tmp_path / "spec_sweep" / "results"
    for spec, stage, detail in [("standard", "accepted", ""),
                                ("highgain", "spec_failed", "missed spec(s): gain_db")]:
        (results / spec).mkdir(parents=True)
        with (results / spec / "one_stage_opamp.csv").open("w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=sw.COLUMNS)
            w.writeheader()
            r = _row(spec=spec, stage=stage, detail=detail,
                     meas={"gain_db": 60.0, "power_w": 1e-3})
            w.writerow({k: r[k] for k in sw.COLUMNS})
    run_info = tmp_path / "spec_sweep" / "run.json"
    run_info.write_text(json.dumps({"tech": "gf180mcu", "n_per_template": 1,
                                    "seed": 0, "commit": "abc1234",
                                    "ngspice": "ngspice-44", "date": "2026-12-03"}),
                        encoding="utf-8")
    tables = tmp_path / "spec_sweep" / "tables.inc"
    sw.render(results, tables, run_info, docs=tmp_path)
    text = tables.read_text(encoding="utf-8")
    assert ".. image:: spec_sweep/acceptance.svg" in text
    assert "``ultragain``" in text  # the spec table lists every spec
    for name in ("outcomes", "acceptance", "missed"):
        assert (tmp_path / "spec_sweep" / f"{name}.svg").exists()


def test_checked_in_tables_match_the_results():
    """The page's tables are a pure function of the checked-in CSVs."""
    if not sw.TABLES.exists():
        pytest.skip("spec sweep not rendered yet")
    rows = sw.load_rows()
    info = json.loads(sw.RUN_INFO.read_text(encoding="utf-8"))
    fig_rel = sw.DATA_DIR.relative_to(sw.DOCS).as_posix()
    assert sw.TABLES.read_text(encoding="utf-8") == sw.render_tables(rows, sw.load_specs(),
                                                     info, fig_rel)
