import re

import pytest
from pathlib import Path

from circuitgenome.cli import main
from circuitgenome.synthesizer.loader import load_modules, load_topologies
from circuitgenome.synthesizer.synthesizer import enumerate_circuits
from circuitgenome.synthesizer.netlist import to_flat_spice

from tests.synthesized import (
    ACTIVE_LOAD_TWO_STAGE,
    CASCODE_TAIL_TWO_STAGE,
    PLAIN_TWO_STAGE,
    RAILS_IN_SPICE_TWO_STAGE,
    make_circuit,
    two_stage_netlist,
)


@pytest.fixture(scope="module")
def sample_netlist(tmp_path_factory):
    modules = load_modules()
    topology = next(t for t in load_topologies() if t.name == "one_stage_opamp")
    simple_modules = {
        "input_pair":      [v for v in modules["input_pair"]      if v.name == "differential_pair_pmos"],
        "load":            [v for v in modules["load"]            if v.name == "active_load_nmos"],
        "tail_current":    [v for v in modules["tail_current"]    if v.name == "current_mirror_tail_pmos"],
    }
    circuit = next(enumerate_circuits(topology, simple_modules))
    spice = to_flat_spice(circuit)
    path = tmp_path_factory.mktemp("cli") / "circuit.ckt"
    path.write_text(spice, encoding="utf-8")
    return path, topology


def test_synthesize_type_ldo_writes_the_ldo_circuits(capsys, tmp_path):
    main(["synthesize", "--type", "ldo", "--output-dir", str(tmp_path)])
    assert "Generated 54 circuits" in capsys.readouterr().out
    netlists = sorted((tmp_path / "ldo_one_stage_ea").glob("*_flat.ckt"))
    assert len(netlists) == 54
    assert len(list((tmp_path / "ldo_one_stage_ea_buffered").glob("*_flat.ckt"))) == 54
    assert len(list((tmp_path / "ldo_two_stage_ea").glob("*_flat.ckt"))) == 324
    assert len(list((tmp_path / "ldo_one_stage_ea_capless").glob("*_flat.ckt"))) == 162
    assert ".subckt circuit_0001 ibias vref vout vdd! gnd!" in netlists[0].read_text(encoding="utf-8")


def test_synthesize_keeps_every_topology_in_its_own_folder(capsys, tmp_path):
    """Both two-stage single-ended templates number from circuit_0001; neither may overwrite the other."""
    main(["synthesize", "--stages", "2", "--output-type", "single_ended",
          "--output-dir", str(tmp_path)])
    out = capsys.readouterr().out
    for name in ("two_stage_opamp_single_ended", "two_stage_opamp_buffered_single_ended"):
        generated = int(re.search(rf"Topology: {name}\n  Generated (\d+) circuits", out).group(1))
        assert len(list((tmp_path / name).glob("*_flat.ckt"))) == generated
    assert not list(tmp_path.glob("*.ckt"))


def test_synthesize_type_ldo_lists_its_modules(capsys):
    main(["synthesize", "--type", "ldo", "--list-modules"])
    out = capsys.readouterr().out
    assert "[pass_device]" in out and "[feedback_network]" in out
    assert "[input_pair]" in out


def test_recognize_sr_only(sample_netlist, capsys):
    path, _ = sample_netlist
    main(["recognize", str(path)])
    out = capsys.readouterr().out
    assert "Recognized structures" in out
    assert "differential_pair_pmos" in out
    assert "Unrecognized devices: none" in out


def test_recognize_with_topology(sample_netlist, capsys):
    path, topology = sample_netlist
    main(["recognize", str(path), "--topology", topology.name])
    out = capsys.readouterr().out
    assert "Slot assignments" in out
    assert "differential_pair_pmos" in out
    assert "(unassigned)" not in out


def test_recognize_unknown_topology(sample_netlist):
    path, _ = sample_netlist
    with pytest.raises(SystemExit) as exc:
        main(["recognize", str(path), "--topology", "nonexistent_topology"])
    assert exc.value.code == 1


_ROOT = Path(__file__).resolve().parent.parent
_PTM_SPEC = _ROOT / "examples" / "two_stage_se_specs" / "spec_ptm45.yaml"


@pytest.mark.parametrize("command", [
    ["recognize"],
    ["size", "--topology", "two_stage_opamp_single_ended", "--spec", str(_PTM_SPEC)],
])
def test_a_netlist_the_parser_refuses_is_an_error_not_a_traceback(command, capsys, tmp_path):
    """The parser's reason is printed as an error, and the command exits 1."""
    path = tmp_path / "bad.ckt"
    path.write_text(".subckt bad a b c d\nm1 a b c d bogus_model\n.ends\n", encoding="utf-8")
    with pytest.raises(SystemExit) as exc:
        main([command[0], str(path), *command[1:]])
    assert exc.value.code == 1
    err = capsys.readouterr().err
    assert err.startswith("Error: ") and "bogus_model" in err and "Traceback" not in err


@pytest.mark.parametrize("marker, template, variants, topology", [
    ("Recognized structures (61):", "two_stage_opamp_single_ended", ACTIVE_LOAD_TWO_STAGE, None),
    ("noninverting_stage_nmos", "three_stage_opamp_nmc_single_ended",
     {k: PLAIN_TWO_STAGE[k] for k in ("input_pair", "load", "tail_current")}, None),
    ("Slot assignments", "two_stage_opamp_single_ended", ACTIVE_LOAD_TWO_STAGE,
     "two_stage_opamp_single_ended"),
])
def test_docs_recognize_examples_are_what_the_cli_prints(marker, template, variants, topology,
                                                         capsys, tmp_path, monkeypatch):
    """The ``recognize`` samples on the CLI page are the command's output for
    the circuits they name; the page abridges them with ``...``."""
    _topology, circuit = make_circuit(template, variants)
    (tmp_path / "circuit_0001_flat.ckt").write_text(to_flat_spice(circuit), encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    main(["recognize", "circuit_0001_flat.ckt"] + (["--topology", topology] if topology else []))
    printed = {" ".join(line.split()) for line in capsys.readouterr().out.splitlines()}
    blocks = _TEXT_BLOCK.findall((_ROOT / "docs" / "usage" / "cli.rst").read_text(encoding="utf-8"))
    (example,) = [block for block in blocks if marker in block]
    shown = [" ".join(line.split()) for line in example.splitlines()]
    assert [line for line in shown if line and line != "..." and line not in printed] == []


def _netlist_file(tmp_path, variants):
    """Write the two-stage circuit built from ``variants`` to a netlist file.

    :param tmp_path: The test's temporary directory.
    :param variants: Slot name to variant name.
    :returns: The file's path, for the CLI to read.
    """
    path = tmp_path / "circuit_flat.ckt"
    path.write_text(two_stage_netlist(variants), encoding="utf-8")
    return path

from circuitgenome.sizer import ngspice_available


def test_size_ptm45_infeasible_verdict(capsys, tmp_path):
    """A cascode tail can't bias at 1.0 V → INFEASIBLE verdict, no table."""
    main(["size", str(_netlist_file(tmp_path, CASCODE_TAIL_TWO_STAGE)), "--topology", "two_stage_opamp_single_ended",
          "--spec", str(_PTM_SPEC), "--tech", "ptm45"])
    out = capsys.readouterr().out
    assert "INFEASIBLE" in out
    # the misleading metrics table is suppressed entirely
    assert "Performance metrics:" not in out
    assert "Open-loop gain" not in out
    # the bias reason is stated inline with the verdict
    assert "cascode tail" in out


def _no_spice(monkeypatch):
    """Force the analytical verdict path (skip the SPICE DC bias check) so the
    verdict-rendering tests are deterministic regardless of ngspice/circuit quirks."""
    monkeypatch.setattr("circuitgenome.sizer.ngspice_available", lambda: False)


def test_size_marginal_verdict(capsys, tmp_path, monkeypatch):
    """Biases but misses spec → MARGINAL with real metrics + ✗ (analytical verdict)."""
    _no_spice(monkeypatch)
    spec = tmp_path / "miss.yaml"
    spec.write_text(
        "vdd: 5.0\nvss: 0.0\nibias: 20.0e-6\ncl: 5.0e-12\n"
        "second_stage_current_ratio: 2.5\ngain_min_db: 80\ngbw_min_hz: 5.0e+6\n"
        "phase_margin_min_deg: 45\nslew_rate_min_vps: 1.0e+5\n", encoding="utf-8")
    main(["size", str(_netlist_file(tmp_path, PLAIN_TWO_STAGE)),
          "--topology", "two_stage_opamp_single_ended",
          "--spec", str(spec), "--tech", "generic"])
    out = capsys.readouterr().out
    assert "MARGINAL" in out
    assert "Performance metrics:" in out  # metrics are real → shown
    assert "Open-loop gain" in out
    assert "✗" in out                     # at least one failing margin


def test_size_feasible_verdict(capsys, tmp_path, monkeypatch):
    """A relaxed spec the design meets → FEASIBLE with the ✓ table (analytical)."""
    _no_spice(monkeypatch)
    spec = tmp_path / "relaxed.yaml"
    spec.write_text(
        "vdd: 5.0\nvss: 0.0\nibias: 20.0e-6\ncl: 5.0e-12\n"
        "second_stage_current_ratio: 2.5\ngain_min_db: 20\ngbw_min_hz: 3.0e+5\n"
        "phase_margin_min_deg: 45\nslew_rate_min_vps: 1.0e+5\n", encoding="utf-8")
    main(["size", str(_netlist_file(tmp_path, PLAIN_TWO_STAGE)),
          "--topology", "two_stage_opamp_single_ended",
          "--spec", str(spec), "--tech", "generic"])
    out = capsys.readouterr().out
    assert "Feasibility: FEASIBLE" in out
    assert "INFEASIBLE" not in out and "MARGINAL" not in out
    assert "Performance metrics:" in out


_TEXT_BLOCK = re.compile(r"\.\. code-block:: text\n\n((?:   .*\n|\n)+)")


@pytest.mark.parametrize("page", ["modules/sizer.rst", "usage/cli.rst"])
def test_docs_size_example_is_what_the_cli_prints(page, capsys, tmp_path, monkeypatch):
    """The generic-tech ``size`` example on the docs pages is the command's
    output for the first two-stage circuit; cli.rst abridges it with ``...``."""
    _no_spice(monkeypatch)
    _topology, circuit = make_circuit("two_stage_opamp_single_ended")
    (tmp_path / "circuit_0001_flat.ckt").write_text(to_flat_spice(circuit), encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    main(["size", "circuit_0001_flat.ckt", "--topology", "two_stage_opamp_single_ended",
          "--spec", str(_ROOT / "examples" / "two_stage_se_specs" / "spec_generic.yaml")])
    printed = {" ".join(line.split()) for line in capsys.readouterr().out.splitlines()}
    blocks = _TEXT_BLOCK.findall((_ROOT / "docs" / page).read_text(encoding="utf-8"))
    (example,) = [block for block in blocks if "Tech: generic_parameterized" in block]
    shown = [" ".join(line.split()) for line in example.splitlines()]
    assert [line for line in shown if line and line != "..." and line not in printed] == []


@pytest.mark.skipif(not ngspice_available(), reason="needs ngspice")
@pytest.mark.spice
def test_size_spice_bias_infeasible(capsys, tmp_path):
    """A wide-swing telescopic load passes the analytical bias checks but rails
    in SPICE → the SPICE DC verdict downgrades it to INFEASIBLE (optimistic
    table suppressed)."""
    main(["size", str(_netlist_file(tmp_path, RAILS_IN_SPICE_TWO_STAGE)), "--topology", "two_stage_opamp_single_ended",
          "--spec", str(_PTM_SPEC), "--tech", "ptm45"])
    out = capsys.readouterr().out
    assert "INFEASIBLE" in out
    assert "SPICE bias check" in out
    assert "Performance metrics:" not in out


@pytest.mark.skipif(not ngspice_available(), reason="needs ngspice")
@pytest.mark.spice
def test_size_ptm45_metrics_from_spice(capsys, tmp_path):
    """A PTM (BSIM4) tech reports the metrics measured by ngspice, not
    analytical: the table is titled as SPICE-sourced and includes the
    CMRR/PSRR/output-swing rows (n/a when a bench could not extract them)."""
    main(["size", str(_netlist_file(tmp_path, PLAIN_TWO_STAGE)),
          "--topology", "two_stage_opamp_single_ended",
          "--spec", str(_PTM_SPEC), "--tech", "ptm45"])
    out = capsys.readouterr().out
    assert "Performance metrics (ngspice / BSIM4):" in out
    assert "Open-loop gain" in out
    table = out.split("Performance metrics")[1]
    assert "CMRR" in table
    assert "PSRR" in table
    assert "Output swing" in table


def test_size_ptm45_requires_ngspice(capsys, monkeypatch, tmp_path):
    """A feasible PTM size hard-errors when ngspice is unavailable rather than
    falling back to (mismatched) analytical metrics."""
    _no_spice(monkeypatch)
    with pytest.raises(SystemExit) as exc:
        main(["size", str(_netlist_file(tmp_path, PLAIN_TWO_STAGE)),
              "--topology", "two_stage_opamp_single_ended",
              "--spec", str(_PTM_SPEC), "--tech", "ptm45"])
    assert exc.value.code == 1
    assert "ngspice" in capsys.readouterr().err


def test_size_spice_model_without_lut_errors(capsys, tmp_path):
    """A SPICE-model tech with no gm/Id LUT exits cleanly instead of using
    the square-law sizer. Synthesised from tech_ptm45.yaml with the gmid_lut
    line removed."""
    import circuitgenome.sizer as _sz
    src = Path(_sz.__file__).parent / "config" / "tech_ptm45.yaml"
    lines = [l for l in src.read_text(encoding="utf-8").splitlines() if "gmid_lut" not in l]
    nolut = tmp_path / "tech_nolut.yaml"
    nolut.write_text("\n".join(lines) + "\n", encoding="utf-8")
    with pytest.raises(SystemExit) as exc:
        main(["size", str(_netlist_file(tmp_path, CASCODE_TAIL_TWO_STAGE)),
              "--topology", "two_stage_opamp_single_ended",
              "--spec", str(_PTM_SPEC), "--tech", str(nolut)])
    assert exc.value.code == 1
    assert "gm/Id LUT" in capsys.readouterr().err
