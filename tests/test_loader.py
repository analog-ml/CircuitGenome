"""Tests for tech-config loading, process-param validation (issue #158) and how
spec files' numbers are read."""
from pathlib import Path

import pytest
import yaml

from circuitgenome.designer.circuit_types import CIRCUIT_TYPES
from circuitgenome.sizer import load_spec, load_tech

_BASE = {
    "name": "t",
    "width": {"min": 1, "max": 10, "step": 1},
    "length": {"min": 1, "max": 5, "step": 1},
    "cap": {"min_pf": 1, "max_pf": 10, "step_pf": 1},
}


def _write(tmp_path: Path, nmos: dict, pmos: dict, **extra) -> Path:
    data = {**_BASE, "nmos": nmos, "pmos": pmos, **extra}
    p = tmp_path / "tech.yaml"
    p.write_text(yaml.safe_dump(data), encoding="utf-8")
    return p


def test_builtin_techs_load():
    """Every bundled tech still loads."""
    for name in ("generic", "ptm45", "gf180mcu", "sky130"):
        assert load_tech(name).name


def test_lut_tech_omits_square_law_params():
    """A LUT-driven PDK tech carries no square-law params at all (#158).

    mu_cox/lam are dead weight, and vth is decoupled too — the load-resistor
    seed now comes from the LUT.
    """
    for name in ("gf180mcu", "sky130"):
        tech = load_tech(name)
        assert tech.gmid_lut
        assert tech.nmos.mu_cox is None and tech.nmos.lam is None
        assert tech.pmos.mu_cox is None and tech.pmos.lam is None
        assert tech.nmos.vth is None and tech.pmos.vth is None


def test_square_law_tech_keeps_mu_cox_and_lam():
    """A tech with no gmid_lut still provides the square-law params."""
    tech = load_tech("generic")
    assert tech.gmid_lut is None
    assert tech.nmos.mu_cox and tech.nmos.lam
    assert tech.pmos.mu_cox and tech.pmos.lam


def test_gmid_tech_may_omit_all_square_law_params(tmp_path):
    """gm/Id tech loads with empty mosfet blocks (no vth/mu_cox/lam)."""
    lut = Path(load_tech("sky130").gmid_lut)
    p = _write(tmp_path, {"gamma": 0.4}, {"gamma": 0.5}, gmid_lut=str(lut))
    tech = load_tech(p)
    assert tech.nmos.vth is None and tech.nmos.mu_cox is None


def test_gmid_tech_may_omit_mosfet_blocks_entirely(tmp_path):
    """gm/Id tech loads with no nmos/pmos blocks at all (#158)."""
    lut = Path(load_tech("sky130").gmid_lut)
    data = {**_BASE, "gmid_lut": str(lut)}  # no nmos:/pmos:
    p = tmp_path / "tech.yaml"
    p.write_text(yaml.safe_dump(data), encoding="utf-8")
    tech = load_tech(p)
    assert tech.nmos.vth is None and tech.pmos.mu_cox is None


def test_square_law_tech_requires_vth(tmp_path):
    p = _write(tmp_path, {"mu_cox": 1e-4, "lam": 0.04},
               {"vth": -0.5, "mu_cox": 1e-4, "lam": 0.04})
    with pytest.raises(ValueError, match="nmos.vth"):
        load_tech(p)


def test_square_law_tech_requires_mu_cox(tmp_path):
    p = _write(tmp_path, {"vth": 0.5, "lam": 0.04},
               {"vth": -0.5, "mu_cox": 1e-4, "lam": 0.04})
    with pytest.raises(ValueError, match="mu_cox"):
        load_tech(p)


def test_square_law_tech_requires_positive_lam(tmp_path):
    p = _write(tmp_path, {"vth": 0.5, "mu_cox": 1e-4, "lam": -0.04},
               {"vth": -0.5, "mu_cox": 1e-4, "lam": 0.04})
    with pytest.raises(ValueError, match="lam"):
        load_tech(p)


def test_vth_sign_validated_for_any_tech(tmp_path):
    p = _write(tmp_path, {"vth": -0.5, "mu_cox": 1e-4, "lam": 0.04},
               {"vth": -0.5, "mu_cox": 1e-4, "lam": 0.04})
    with pytest.raises(ValueError, match="nmos.vth"):
        load_tech(p)


def test_a_folder_does_not_hide_a_builtin_tech(tmp_path, monkeypatch):
    """A folder named after a built-in tech in the working directory."""
    (tmp_path / "sky130").mkdir()
    monkeypatch.chdir(tmp_path)
    assert load_tech("sky130").name == "sky130_1v8"
    assert load_tech(Path("sky130")).name == "sky130_1v8"


def test_a_file_named_after_a_builtin_tech_is_read(tmp_path, monkeypatch):
    square_law = {"vth": 0.4, "mu_cox": 1e-4, "lam": 0.1}
    _write(tmp_path, square_law, {**square_law, "vth": -0.4}).rename(tmp_path / "sky130")
    monkeypatch.chdir(tmp_path)
    assert load_tech("sky130").name == "t"


def test_a_wrong_path_is_not_taken_for_a_builtin_tech(tmp_path):
    """Only the bare name means the built-in config, not a path that ends in it."""
    with pytest.raises(FileNotFoundError):
        load_tech(tmp_path / "sky130")
    (tmp_path / "sky130").mkdir()
    with pytest.raises(OSError):
        load_tech(tmp_path / "sky130")


_EXAMPLES = Path(__file__).resolve().parent.parent / "examples"


@pytest.mark.parametrize("circuit_type, spec_file", [
    ("opamp", "two_stage_se_specs/spec_gf180.yaml"),
    ("ldo", "ldo_specs/spec_gf180.yaml"),
    ("comparator", "comparator_specs/spec_gf180.yaml"),
    ("vco", "vco_specs/spec_gf180.yaml"),
    ("filter", "filter_specs/spec_gf180_highpass.yaml"),
    ("bandgap", "bandgap_specs/spec_gf180.yaml"),
    ("charge_pump", "charge_pump_specs/spec_gf180.yaml"),
    ("sample_hold", "sample_hold_specs/spec_gf180.yaml"),
])
def test_spec_numbers_written_as_text_load_as_numbers(tmp_path, circuit_type, spec_file):
    """YAML reads ``20e-6`` as text; a spec with every number as text loads the same."""
    load = CIRCUIT_TYPES[circuit_type].load_spec
    data = yaml.safe_load((_EXAMPLES / spec_file).read_text(encoding="utf-8"))
    path = tmp_path / "spec.yaml"
    path.write_text(yaml.safe_dump({key: str(value) for key, value in data.items()}),
                    encoding="utf-8")
    assert load(path) == load(_EXAMPLES / spec_file)


def test_spec_exponents_and_empty_bounds(tmp_path):
    path = tmp_path / "spec.yaml"
    path.write_text("vdd: 3.3\nvss: 0\nibias: 20e-6\ncl: 5e-12\n"
                    "gbw_min_hz: 1.0e7\ngain_min_db:\nnote: a two-stage op-amp\n",
                    encoding="utf-8")
    spec = load_spec(path)
    assert (spec.ibias, spec.cl, spec.gbw_min_hz) == (20e-6, 5e-12, 1e7)
    assert spec.gain_min_db is None


def test_a_spec_value_that_is_no_number_is_refused_by_name(tmp_path):
    path = tmp_path / "spec.yaml"
    path.write_text("vdd: 3.3\nvss: 0.0\nibias: 20uA\ncl: 5.0e-12\n", encoding="utf-8")
    with pytest.raises(ValueError, match="ibias must be a number, got '20uA'"):
        load_spec(path)
