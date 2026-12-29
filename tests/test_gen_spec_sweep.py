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


def _is_fully_differential(row: dict) -> bool:
    """Whether a sweep row's template has a differential output."""
    return "fully_differential" in row["template"]


def _stage_count(row: dict) -> str:
    """A sweep row's template's stage count: ``one``, ``two`` or ``three``."""
    return row["template"].split("_")[0]


def _median_ratio(rows: list[dict], key: str, target: float) -> float:
    """The median of one measured metric over a target, by the page's median.

    :param rows: the sweep rows to read; those without the metric are left out.
    :param key: the metric's key, e.g. ``gbw_hz``.
    :param target: what each measurement is divided by.
    :returns: the median ratio.
    """
    return sw._median([r[f"meas_{key}"] / target for r in rows if r[f"meas_{key}"] is not None])


def _compared(rows: list[dict], spec: str) -> list[dict]:
    """The rows of one spec whose measurements were compared with its targets."""
    return [r for r in rows if r["spec"] == spec and sw.reached_spec_gate(r)]


def _accepted(rows: list[dict], spec: str) -> list[dict]:
    """The accepted rows of one spec."""
    return [r for r in rows if r["spec"] == spec and r["stage"] == "accepted"]


BENCHMARK_SPECS = [name for name in sw.load_specs() if not name.endswith("_100ua")]


def test_docs_the_sweep_accepts_1261_and_gbw_is_the_most_missed_target():
    """17,556 evaluations, 1,261 accepted; GBW is the most-missed target on 8
    of the 11 benchmark specs, and the accepted counts rank by the GBW
    target."""
    from collections import Counter

    rows = sw.load_rows()
    assert len(rows) == 17556
    assert sum(r["stage"] == "accepted" for r in rows) == 1261
    most_missed = {}
    for spec in BENCHMARK_SPECS:
        compared = _compared(rows, spec)
        key, count = Counter(k for r in compared for k in sw.missed_metrics(r)).most_common(1)[0]
        most_missed[spec] = (key, round(100 * count / len(compared)))
    assert sum(key == "gbw_hz" for key, _ in most_missed.values()) == 8
    assert most_missed["standard"] == ("gbw_hz", 67)
    assert most_missed["lowpower"] == ("power_w", 77)
    assert most_missed["ultragain"] == ("gain_db", 53)
    assert most_missed["tight"] == ("phase_margin_deg", 70)
    assert {spec: len(_accepted(rows, spec))
            for spec in ("standard", "highgain", "ultragain", "wideband", "tight")} == \
        {"standard": 119, "highgain": 270, "ultragain": 366, "wideband": 1, "tight": 5}


def test_docs_the_sweep_reads_gbw_and_power_as_the_page_says():
    """Single-ended multi-stage designs measure a median 0.94× the 5 MHz
    target and 59 % miss it; the fully-differential ones 0.77× and 0.85×,
    with three-stage ones drawing a median 2.4 mW.  At ``wideband`` the
    medians are 0.50× and 0.74×."""
    rows, specs = sw.load_rows(), sw.load_specs()
    standard = [r for r in _compared(rows, "standard") if _stage_count(r) != "one"]
    single_ended = [r for r in standard if not _is_fully_differential(r)]
    target = specs["standard"]["gbw_min_hz"]
    assert round(_median_ratio(single_ended, "gbw_hz", target), 2) == 0.94
    assert round(100 * sum("gbw_hz" in sw.missed_metrics(r) for r in single_ended)
                 / len(single_ended)) == 59
    differential = {stages: [r for r in standard
                             if _is_fully_differential(r) and _stage_count(r) == stages]
                    for stages in ("two", "three")}
    assert round(_median_ratio(differential["two"], "gbw_hz", target), 2) == 0.77
    assert round(_median_ratio(differential["three"], "gbw_hz", target), 2) == 0.85
    power_mw = [1e3 * r["meas_power_w"] for r in differential["three"]]
    assert (round(sw._median(power_mw), 1), round(min(power_mw), 1)) == (2.4, 1.7)
    assert sum(fields["power_max_w"] <= 2.0e-3 for name, fields in specs.items()
               if name in BENCHMARK_SPECS) == 8
    wideband = [r for r in _compared(rows, "wideband") if _stage_count(r) != "one"]
    target = specs["wideband"]["gbw_min_hz"]
    assert round(_median_ratio([r for r in wideband if not _is_fully_differential(r)],
                               "gbw_hz", target), 2) == 0.50
    assert round(_median_ratio([r for r in wideband if _is_fully_differential(r)],
                               "gbw_hz", target), 2) == 0.74


def test_docs_five_times_the_bias_current_does_not_rescue_the_fast_specs():
    """At 100 µA two-stage single-ended designs reach 1.13× and 0.72× the
    ``highspeed`` and ``wideband`` GBW targets, but 85–94 % of the compared
    circuits miss the power budget; 17, 4 and 0 designs are accepted."""
    rows, specs = sw.load_rows(), sw.load_specs()
    boosted = ("highspeed_100ua", "wideband_100ua", "tight_100ua")
    assert [len(_accepted(rows, spec)) for spec in boosted] == [17, 4, 0]
    assert len(_accepted(rows, "highspeed")) == 17
    assert {_stage_count(r) for r in _accepted(rows, "highspeed_100ua")} == {"one", "two"}
    assert {r["template"] for r in _accepted(rows, "wideband_100ua")} == \
        {"two_stage_opamp_single_ended"}
    gbw, power, missed, stopped = {}, {}, [], {}
    for spec in boosted:
        compared = _compared(rows, spec)
        single_ended = {stages: [r for r in compared if _stage_count(r) == stages
                                 and not _is_fully_differential(r)]
                        for stages in ("two", "three")}
        gbw[spec] = round(_median_ratio(single_ended["two"], "gbw_hz",
                                        specs[spec]["gbw_min_hz"]), 2)
        power[spec] = tuple(round(_median_ratio(single_ended[stages], "power_w", 1e-3), 1)
                            for stages in ("two", "three"))
        missed.append(round(100 * sum("power_w" in sw.missed_metrics(r) for r in compared)
                            / len(compared)))
        details = [(r["detail"], _is_fully_differential(r)) for r in rows
                   if r["spec"] == spec and r["stage"] == "bias_infeasible"]
        stopped[spec] = (len(details),
                         sum("right-half-plane pole" in d for d, _ in details),
                         sum("do not settle" in d and fd for d, fd in details),
                         sum("in triode: mp3_tail_current" in d and not fd for d, fd in details))
    assert (gbw["highspeed_100ua"], gbw["wideband_100ua"]) == (1.13, 0.72)
    assert power == {"highspeed_100ua": (3.7, 6.7), "wideband_100ua": (3.7, 6.7),
                     "tight_100ua": (4.0, 6.7)}
    assert (min(missed), max(missed)) == (85, 94)
    assert stopped == {"highspeed_100ua": (151, 112, 11, 27),
                       "wideband_100ua": (185, 120, 38, 24),
                       "tight_100ua": (236, 152, 46, 29)}


def test_docs_the_sweep_accepts_by_template_as_the_page_says():
    """Fully-differential templates pass almost only ``ultragain``; the
    nested-Miller three-stage single-ended template has accepts on 10 of the
    11 specs, and 30 of the 54 one-stage designs meet ``highgain``."""
    from collections import Counter

    rows = sw.load_rows()
    ultragain = Counter(r["template"] for r in _accepted(rows, "ultragain")
                        if _is_fully_differential(r))
    assert sorted(n for t, n in ultragain.items() if t.startswith("three")) == [11, 31, 31, 54]
    assert sorted(n for t, n in ultragain.items() if t.startswith("two")) == [13, 17]
    elsewhere = Counter(spec for spec in BENCHMARK_SPECS if spec != "ultragain"
                        for r in _accepted(rows, spec) if _is_fully_differential(r))
    assert elsewhere == {"highspeed": 5, "highgain": 1, "highpsrr": 1}

    nested_miller = "three_stage_opamp_nmc_single_ended"
    without = [spec for spec in BENCHMARK_SPECS
               if not any(r["template"] == nested_miller for r in _accepted(rows, spec))]
    assert without == ["lowpower"]
    assert sum(r["template"] == nested_miller for r in _accepted(rows, "highspeed")) == 9
    fastest = _accepted(rows, "wideband") + _accepted(rows, "tight")
    assert len(fastest) == 6
    assert all(r["template"] == nested_miller
               and "third_stage=cascode_common_source" in r["variants"] for r in fastest)
    lowpower = _accepted(rows, "lowpower")
    assert len(lowpower) == 50
    assert all(_stage_count(r) in ("one", "two") and not _is_fully_differential(r)
               for r in lowpower)

    one_stage = {spec: sum(r["template"] == "one_stage_opamp" for r in _accepted(rows, spec))
                 for spec in ("highgain", "precision", "ultragain")}
    assert one_stage == {"highgain": 30, "precision": 0, "ultragain": 0}
    assert sum(r["template"] == "one_stage_opamp" and r["spec"] == "highgain" for r in rows) == 54


def test_docs_the_sweep_stops_designs_where_the_page_says():
    """Of 1,634 bias-infeasible designs the sizer stops 1,258 three-stage
    ones on a right-half-plane pole and the SPICE bias check 376; of 204
    unverified ones 121 are nested-Miller single-ended."""
    rows = sw.load_rows()
    infeasible = [r for r in rows if r["stage"] == "bias_infeasible"]
    unstable = [r for r in infeasible if "right-half-plane pole" in r["detail"]]
    assert (len(infeasible), len(unstable)) == (1634, 1258)
    assert {_stage_count(r) for r in unstable} == {"three"}
    assert sum(_is_fully_differential(r) for r in unstable) == 871
    assert [sum(r["spec"] == spec for r in unstable) for spec in ("wideband", "tight")] == \
        [212, 198]
    spice = [r for r in infeasible if r not in unstable]
    assert all(r["detail"].startswith("SPICE bias check") for r in spice)
    assert sum("do not settle" in r["detail"] and _is_fully_differential(r) for r in spice) == 218
    assert sum("in triode" in r["detail"] and not _is_fully_differential(r) for r in spice) == 111
    assert sum("railed" in r["detail"] for r in spice) == 47
    assert len(spice) == 218 + 111 + 47

    unverified = [r for r in rows if r["stage"] == "unverified"]
    nested_miller = [r for r in unverified if r["template"] == "three_stage_opamp_nmc_single_ended"]
    assert (len(unverified), len(nested_miller)) == (204, 121)
    assert sum(r["spec"] in ("wideband", "tight", "highspeed") for r in nested_miller) == 100
    no_phase = [r for r in unverified if "AC phase" in r["detail"]]
    assert len(no_phase) == 135 and all("gbw_min_hz" in r["detail"] for r in no_phase)
    assert all(r["detail"].endswith("not SPICE-measurable: slew_rate_min_vps")
               for r in unverified if r not in no_phase)


def test_docs_the_bias_ceiling_warning_fires_where_the_page_says():
    """Re-sizing the first 8 sampled circuits of each template: at
    ``standard`` the input-pair ceiling warning fires on every one-stage
    design, on 5–8 of 8 on each fully-differential template and on no
    single-ended multi-stage one, which a later stage's ceiling warns of at
    ``wideband``.  The five warned two-stage fully-differential designs are
    predicted at 3.78–4.00 MHz and measured at 3.79–3.94 MHz."""
    from itertools import islice

    from circuitgenome.recognizer import assign_slots, parse, recognize
    from circuitgenome.sizer import SizingSpec, load_tech, size_circuit
    from circuitgenome.synthesizer import enumerate_circuits, to_flat_spice
    from circuitgenome.synthesizer.loader import load_modules, load_topologies

    ceiling, input_pair = "weak-inversion ceiling", "input-pair gm requirement exceeds"
    rows, specs = sw.load_rows(), sw.load_specs()
    tech, modules = load_tech(sw.TECH), load_modules()
    measured = {(r["template"], r["index"]): r["meas_gbw_hz"]
                for r in rows if r["spec"] == "standard"}
    fired, probed_two_stage = {}, []
    for topology in load_topologies():
        name = topology.name
        single_ended_multi_stage = "single_ended" in name
        first = sorted(i for template, i in measured if template == name)[:8]
        circuits = [(i, to_flat_spice(circuit, name=f"circuit_{i:05d}")) for i, circuit
                    in enumerate(islice(enumerate_circuits(topology, modules), first[-1]), 1)
                    if i in first]
        for spec_name in ("standard", "wideband") if single_ended_multi_stage else ("standard",):
            warned = 0
            for index, text in circuits:
                parsed = parse(text)
                recognized = recognize(parsed)
                result = size_circuit(parsed, recognized, assign_slots(recognized, topology),
                                      topology, tech, SizingSpec(**specs[spec_name]))
                hits = [w for w in result.warnings if ceiling in w]
                if spec_name == "wideband":
                    warned += bool(hits)
                    continue
                warned += any(input_pair in w for w in hits)
                if name == "two_stage_opamp_fully_differential" and hits:
                    probed_two_stage.append((result.metrics["gbw_hz"], measured[name, index]))
            fired[name, spec_name] = warned

    at_standard = {name: n for (name, spec_name), n in fired.items() if spec_name == "standard"}
    assert at_standard.pop("one_stage_opamp") == 8
    assert {n for name, n in at_standard.items() if "single_ended" in name} == {0}
    assert sorted(n for name, n in at_standard.items() if "fully_differential" in name) == \
        [5, 6, 8, 8, 8, 8]
    at_wideband = [n for (_, spec_name), n in fired.items() if spec_name == "wideband"]
    assert at_wideband == [8] * 6
    predicted_mhz = sorted(round(p / 1e6, 2) for p, _ in probed_two_stage)
    measured_mhz = sorted(round(m / 1e6, 2) for _, m in probed_two_stage)
    assert len(probed_two_stage) == 5
    assert (predicted_mhz[0], predicted_mhz[-1]) == (3.78, 4.00)
    assert (measured_mhz[0], measured_mhz[-1]) == (3.79, 3.94)
