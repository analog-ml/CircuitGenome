"""Load technology parameters from YAML config files.

The op-amp's performance spec is loaded by
:func:`~circuitgenome.sizer.opamp.loader.load_spec`.
"""
from __future__ import annotations
from pathlib import Path

import yaml

from .models import GridSpec, MismatchParams, MosfetParams, SpiceLib, TechParams

_BUILTIN_DIR = Path(__file__).parent / "config"


def _validate_mosfets(
    nmos: MosfetParams, pmos: MosfetParams, *, is_square_law: bool
) -> None:
    """Reject silently-broken process params at load time (issue #158).

    gm/Id (LUT) techs may omit ``vth``/``mu_cox``/``lam`` entirely — the LUT
    supplies every operating-point voltage. Square-law techs (no
    ``gmid_lut``) require all three, with ``lam``/``mu_cox`` positive and the
    ``vth`` sign matching the polarity, so a bad fit can't be committed silently.

    :param nmos: The NMOS process parameters read from the YAML.
    :param pmos: The PMOS process parameters read from the YAML.
    :param is_square_law: ``True`` for a tech without a gm/Id LUT, which
        the square-law sizer sizes from these parameters.
    :raises ValueError: When a parameter is missing or has the wrong sign.
    """
    if not is_square_law:
        # Only sanity-check a vth if one is present (it is optional here).
        if nmos.vth is not None and nmos.vth <= 0:
            raise ValueError(f"nmos.vth must be positive, got {nmos.vth}")
        if pmos.vth is not None and pmos.vth >= 0:
            raise ValueError(f"pmos.vth must be negative, got {pmos.vth}")
        return
    if nmos.vth is None or nmos.vth <= 0:
        raise ValueError(
            f"nmos.vth must be a positive number for a square-law tech "
            f"(no gmid_lut), got {nmos.vth}")
    if pmos.vth is None or pmos.vth >= 0:
        raise ValueError(
            f"pmos.vth must be a negative number for a square-law tech "
            f"(no gmid_lut), got {pmos.vth}")
    for name, p in (("nmos", nmos), ("pmos", pmos)):
        if p.mu_cox is None or p.mu_cox <= 0:
            raise ValueError(
                f"{name}.mu_cox must be a positive number for a square-law tech "
                f"(no gmid_lut), got {p.mu_cox}")
        if p.lam is None or p.lam <= 0:
            raise ValueError(
                f"{name}.lam must be a positive number for a square-law tech "
                f"(no gmid_lut), got {p.lam}")


def load_tech(path: Path | str | None = None) -> TechParams:
    """Load :class:`~.models.TechParams` from a YAML file.

    :param path: Path to the technology YAML file, or the short name of a
        built-in config (e.g. ``"ptm45"``, ``"generic"``, resolving to the
        bundled ``tech_<name>.yaml``). A file with that name is read instead
        of the built-in config; a folder with that name is not. Defaults to
        the built-in ``tech_generic.yaml`` when ``None``.
    :returns: Parsed :class:`~.models.TechParams`.
    :raises FileNotFoundError: If the given path does not exist and is not a
        built-in config name.
    :raises KeyError: If a required field is missing from the YAML.
    """
    if path is None:
        path = _BUILTIN_DIR / "tech_generic.yaml"
    elif not Path(path).is_file():
        # Not a file → treat as a built-in config name ("ptm45" → tech_ptm45.yaml).
        # The whole path must be the name: "pdks/sky130" is a wrong path, not sky130.
        builtin = _BUILTIN_DIR / f"tech_{Path(path)}.yaml"
        if builtin.exists():
            path = builtin
    with open(path, encoding="utf-8") as f:
        data = yaml.safe_load(f)

    def _mosfet(d: dict) -> MosfetParams:
        """Read one polarity's process parameters.

        :param d: The YAML's ``nmos`` or ``pmos`` block; a key it omits
            keeps the default of :class:`~.models.MosfetParams`.
        :returns: The parameters, each number read as a float.
        """
        return MosfetParams(
            vth=float(d["vth"]) if "vth" in d else None,
            mu_cox=float(d["mu_cox"]) if "mu_cox" in d else None,
            lam=float(d["lam"]) if "lam" in d else None,
            gamma=float(d.get("gamma", 0.0)),
            phi=float(d.get("phi", 0.7)),
            cox=float(d["cox"]) if "cox" in d else None,
            cdb=float(d["cdb"]) if "cdb" in d else None,
            mismatch=(MismatchParams(**{k: float(v) for k, v in d["mismatch"].items()})
                      if "mismatch" in d else None),
        )

    def _grid(d: dict, min_key: str = "min", max_key: str = "max") -> GridSpec:
        """Read one size grid.

        :param d: The YAML's ``width`` or ``length`` block, in µm.
        :param min_key: The key of the grid's smallest value.
        :param max_key: The key of the grid's largest value.
        :returns: The grid, with its step read from the ``step`` key.
        """
        return GridSpec(
            min=float(d[min_key]),
            max=float(d[max_key]),
            step=float(d["step"]),
        )

    cap_d = data["cap"]

    def _resolve(rel: str | None) -> str | None:
        """Make a file path from the YAML absolute.

        :param rel: The path as written; a relative one is taken from the
            folder of the technology file.
        :returns: The absolute path, or ``None`` when ``rel`` is empty or
            ``None``.
        """
        if not rel:
            return None
        p = Path(rel)
        if not p.is_absolute():
            p = Path(path).resolve().parent / p
        return str(p)

    # Resolve relative to the config file's directory, as absolute paths:
    # ngspice runs from its own temporary directory (spice.ngspice._ngspice).
    spice_model = _resolve(data.get("spice_model"))
    gmid_lut = _resolve(data.get("gmid_lut"))
    iv_table = _resolve(data.get("iv_table"))
    bjt_table = _resolve(data.get("bjt_table"))

    spice_lib = None
    lib_d = data.get("spice_lib")
    if lib_d:
        spice_lib = SpiceLib(
            file=_resolve(lib_d["file"]),
            corner=str(lib_d.get("corner", "typical")),
            design=_resolve(lib_d.get("design")),
            corners=[str(c) for c in lib_d.get("corners", [])],
            mismatch_switch=lib_d.get("mismatch_switch"),
            bjt_corners={str(k): str(v)
                         for k, v in (lib_d.get("bjt_corners") or {}).items()},
        )
    device_map = data.get("device_map")
    if device_map is not None:
        device_map = {str(k): str(v) for k, v in device_map.items()}
    device_handle = data.get("device_handle")
    if device_handle is not None:
        device_handle = {str(k): str(v) for k, v in device_handle.items()}

    # The nmos/pmos blocks are optional for gm/Id techs (they may carry only
    # gamma/phi, or nothing); square-law techs are caught by _validate_mosfets.
    nmos = _mosfet(data.get("nmos") or {})
    pmos = _mosfet(data.get("pmos") or {})
    _validate_mosfets(nmos, pmos, is_square_law=gmid_lut is None)

    return TechParams(
        name=str(data["name"]),
        nmos=nmos,
        pmos=pmos,
        width=_grid(data["width"]),
        length=_grid(data["length"]),
        cap=GridSpec(
            min=float(cap_d["min_pf"]),
            max=float(cap_d["max_pf"]),
            step=float(cap_d["step_pf"]),
        ),
        spice_model=spice_model,
        gmid_lut=gmid_lut,
        iv_table=iv_table,
        bjt_table=bjt_table,
        spice_lib=spice_lib,
        device_map=device_map,
        device_handle=device_handle,
        wl_units=str(data.get("wl_units", "m")),
    )
