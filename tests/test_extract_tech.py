"""Tests for scripts/extract_tech.py: the fits, and what a pass writes to a
tech YAML.

No test runs ngspice.  The fits read made-up curves, and the passes get
made-up fit results and work on copies of the bundled tech files.
"""
import importlib.util
import shutil
import sys
from pathlib import Path

import numpy as np
import pytest
import yaml

from circuitgenome.sizer import load_tech

_TOOL = Path(__file__).resolve().parent.parent / "scripts" / "extract_tech.py"
_spec = importlib.util.spec_from_file_location("extract_tech", _TOOL)
et = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(et)

#: node -> its bundled tech file.
TECH_FILES = {"45": "tech_ptm45.yaml", "gf180mcu": "tech_gf180mcu.yaml",
              "sky130": "tech_sky130.yaml"}
BODY_EFFECT = {"nmos": {"gamma": 0.1234, "phi": 0.5678},
               "pmos": {"gamma": 0.2345, "phi": 0.6789}}
SQUARE_LAW = {"nmos": {"mu_cox": 1.5e-4, "vth": 0.31, "lam": 0.11},
              "pmos": {"mu_cox": 0.5e-4, "vth": -0.32, "lam": 0.22}}


@pytest.fixture
def config(tmp_path, monkeypatch):
    """A copy of the bundled tech files, which the script writes to instead."""
    for name in TECH_FILES.values():
        shutil.copy(et._CONFIG / name, tmp_path / name)
    monkeypatch.setattr(et, "_CONFIG", tmp_path)
    monkeypatch.setattr(et, "extract_body_effect", lambda node: BODY_EFFECT)
    monkeypatch.setattr(et, "extract", lambda node: SQUARE_LAW)
    return tmp_path


def _run(monkeypatch, *args: str) -> None:
    """Run the script's command line.

    :param args: its arguments.
    """
    monkeypatch.setattr(sys, "argv", ["extract_tech.py", *args])
    et.main()


def _with_values(data: dict, values: dict) -> dict:
    """A tech file's data with some device numbers replaced.

    :param data: the parsed tech file.
    :param values: device -> key -> number.
    :returns: the new data; ``data`` is unchanged.
    """
    return {**data, **{dev: {**data[dev], **numbers} for dev, numbers in values.items()}}


def _changed_lines(before: str, after: str) -> list[str]:
    """The new text of every line that differs between two same-length files."""
    old, new = before.splitlines(), after.splitlines()
    assert len(old) == len(new)
    return [b for a, b in zip(old, new) if a != b]


# --------------------------------------------------------------------------
# What a pass writes
# --------------------------------------------------------------------------

def test_body_effect_pass_updates_gamma_and_phi_and_nothing_else(config, monkeypatch):
    """The PDK files have no ``lam:`` line, and used to lose both keys."""
    before = {name: (config / name).read_text(encoding="utf-8") for name in TECH_FILES.values()}
    _run(monkeypatch, "--body-effect")
    for name, old in before.items():
        new = (config / name).read_text(encoding="utf-8")
        assert yaml.safe_load(new) == _with_values(yaml.safe_load(old), BODY_EFFECT)
        assert _changed_lines(old, new) == [
            "  gamma: 0.1234          # √V   body-effect coefficient γ (issue #106)",
            "  phi: 0.5678            # V    surface potential 2φF",
            "  gamma: 0.2345          # √V   body-effect coefficient γ (issue #106)",
            "  phi: 0.6789            # V    surface potential 2φF"]


@pytest.mark.parametrize("name", TECH_FILES.values())
def test_body_effect_is_added_to_a_block_that_has_none(config, monkeypatch, name):
    """Removing the pair and running the pass gives the same file as updating it."""
    path = config / name
    full = path.read_text(encoding="utf-8")
    path.write_text("".join(line for line in full.splitlines(keepends=True)
                            if line.split(":")[0].strip() not in ("gamma", "phi")),
                    encoding="utf-8")
    assert "gamma" not in yaml.safe_load(path.read_text(encoding="utf-8"))["nmos"]
    _run(monkeypatch, "--body-effect")
    added = path.read_text(encoding="utf-8")
    path.write_text(full, encoding="utf-8")
    _run(monkeypatch, "--body-effect")
    assert added == path.read_text(encoding="utf-8")


def test_no_flag_run_refits_the_ptm_node_and_keeps_the_rest(config, monkeypatch):
    """It used to rewrite tech_ptm45.yaml without its gm/Id table, gamma, phi
    and cox, then crash on the first PDK node."""
    before = {name: (config / name).read_text(encoding="utf-8") for name in TECH_FILES.values()}
    _run(monkeypatch)
    after = {name: (config / name).read_text(encoding="utf-8") for name in TECH_FILES.values()}
    ptm = TECH_FILES["45"]
    assert yaml.safe_load(after[ptm]) == _with_values(yaml.safe_load(before[ptm]), SQUARE_LAW)
    assert len(_changed_lines(before[ptm], after[ptm])) == 6
    for name in (TECH_FILES["gf180mcu"], TECH_FILES["sky130"]):
        assert after[name] == before[name]


def test_a_refit_records_its_extraction_point(config, monkeypatch):
    monkeypatch.setitem(et.NODES, "45", {**et.NODES["45"], "l_ext_um": 0.2})
    _run(monkeypatch, "--node", "45")
    text = (config / TECH_FILES["45"]).read_text(encoding="utf-8")
    assert text.count("# Extraction point:") == 1
    assert "# Extraction point: Vdd=1.0 V, W=1.0 um, L=0.2 um\n" in text


def test_a_node_without_a_file_gets_a_loadable_one(config, monkeypatch):
    (config / TECH_FILES["45"]).unlink()
    _run(monkeypatch, "--node", "45")
    tech = load_tech(config / TECH_FILES["45"])
    assert tech.name == "ptm45_hp" and tech.length.min == 0.045
    for dev, fit in SQUARE_LAW.items():
        device = getattr(tech, dev)
        assert {key: getattr(device, key) for key in fit} == pytest.approx(fit)


def test_a_pdk_node_without_a_pass_is_refused(config, monkeypatch, capsys):
    """It has no model card to fit the square law to."""
    with pytest.raises(SystemExit) as exc:
        _run(monkeypatch, "--node", "gf180mcu")
    assert exc.value.code == 2
    assert "gf180mcu has no square-law fit" in capsys.readouterr().err


# --------------------------------------------------------------------------
# The fits, on curves drawn from the model each one fits
# --------------------------------------------------------------------------

def test_transfer_fit_finds_the_square_law():
    mu_cox, vth, w_um, l_um = 2e-4, 0.4, 10.0, 0.5
    vgs = np.linspace(0.0, 1.8, 401)
    current = 0.5 * mu_cox * w_um / l_um * np.clip(vgs - vth, 0.0, None) ** 2
    assert et._fit_transfer(vgs, current, w_um, l_um) == pytest.approx((vth, mu_cox))


def test_output_fit_finds_lambda():
    vds = np.linspace(0.0, 1.8, 401)
    assert et._fit_lambda(vds, 1e-4 * (1.0 + 0.15 * vds), 1.8) == pytest.approx(0.15)


def test_body_effect_fit_finds_gamma_and_phi():
    gamma, phi = 0.45, 0.80
    vsb = np.linspace(0.0, 1.0, 6)
    vth = 0.5 + gamma * (np.sqrt(phi + vsb) - np.sqrt(phi))
    assert et._fit_body_effect(vsb, vth) == pytest.approx((gamma, phi))
