#!/usr/bin/env python3
"""Extract square-law sizing parameters (mu_cox, vth, lam) from a BSIM4 card.

The CircuitGenome sizer uses a square-law MOSFET model
(``gm = sqrt(2*mu_cox*(W/L)*IDS)``, ``gd = lam*IDS``).  Real PDK / predictive
models (here: ASU Predictive Technology Models, BSIM4 ``level=54``) carry
hundreds of parameters instead.  This tool fits *effective* square-law equivalents
by simulating the actual BSIM4 device in ngspice and fitting:

* **vth / mu_cox** from a transfer sweep (``Id`` vs ``Vgs`` at ``Vds=Vdd``):
  in strong inversion ``sqrt(Id) = sqrt(mu_cox*W/(2L)) * (Vgs - vth)``, so a
  linear fit of ``sqrt(Id)`` vs ``Vgs`` gives ``vth`` (x-intercept) and
  ``mu_cox = 2 * slope**2 * L / W``.
* **lam** from an output sweep (``Id`` vs ``Vds`` at fixed overdrive): in
  saturation ``Id = Id0 * (1 + lam*Vds)``, so ``lam = slope / intercept``.

Because mu_cox(effective) and lam are bias/length dependent, the extraction
geometry (``Wext``, ``Lext``) and bias are recorded in the emitted YAML header.

An ``--iv`` pass tabulates the large-signal drain current, ``Id/W`` over a
``Vgs`` × ``Vds`` grid from 0 to Vdd per channel length, for devices the
gm/Id table does not cover: switches driven fully on, and devices far above
threshold (issue #415).

A ``--gate-caps`` pass adds the gate's capacitances to an existing gm/Id LUT:
``Cgs`` and ``Cgd`` per µm of width, measured with a small AC signal so that
they include the overlap capacitances the model's intrinsic ``cgg`` leaves
out (issue #459).

A ``--bjt`` pass tabulates a node's unit PNP: the emitter-base voltage of
the diode-connected device over emitter current × temperature, which a
bandgap reference's sizer reads (issue #496).  Only a node that names a PNP
has one.

A ``--body-effect`` pass additionally fits the square-law body-effect pair
(``γ``, ``2φF``) from a reverse-body-bias sweep of ``vth`` and injects them
into the tech YAML — the rail planner uses them to place cascode gates that
sit off their body rail (issue #106).

Usage::

    python3 scripts/extract_tech.py                     # refit the square law of the PTM nodes
    python3 scripts/extract_tech.py --node 45           # one PTM node
    python3 scripts/extract_tech.py --gm-id --node gf180mcu       # gm/Id LUT only
    python3 scripts/extract_tech.py --gate-caps --node gf180mcu   # add Cgs/Cgd to the LUT
    python3 scripts/extract_tech.py --iv --node gf180mcu          # I–V table only
    python3 scripts/extract_tech.py --body-effect --node gf180mcu # γ/2φF only
    python3 scripts/extract_tech.py --bjt --node gf180mcu         # PNP table only

Requires: ngspice on PATH, numpy.
"""
from __future__ import annotations

import argparse
import re
import subprocess
import tempfile
from pathlib import Path

import numpy as np

_HERE = Path(__file__).resolve().parent
_SHARED = _HERE.parent / "circuitgenome" / "sizer"
_CONFIG = _SHARED / "config"
_MODELS = _CONFIG / "models"
_PDK = _SHARED / "pdk"

# Per-node extraction + geometry-grid settings.  Grids are node-appropriate
# starting points (um / pF); mu_cox/vth/lam are filled by extraction.
#
# ``kind`` selects the SPICE device interface:
#   "model" (default) — flat ``.include`` of a BSIM4 card defining ``.model
#                       nmos``/``pmos`` (PTM); devices are ``M`` instances.
#   "pdk"             — foundry library: ``.include`` a design file then
#                       ``.lib <file> <corner>``; devices are subcircuits (``X``)
#                       named ``nmos_dev``/``pmos_dev`` with the BSIM4 device at
#                       the internal node ``m0`` (handle ``@m.x1.m0``).
NODES: dict[str, dict] = {
    "gf180mcu": dict(
        kind="pdk",
        design="gf180/ngspice/design.ngspice",
        lib="gf180/ngspice/sm141064.ngspice", corner="typical",
        nmos_dev="nmos_3p3", pmos_dev="pmos_3p3",
        # The unit vertical PNP (collector on the substrate) and the library
        # section that holds its model at the nominal corner.
        pnp_dev="vpnp_10x10", bjt_section="bjt_typical",
        vdd=3.3, l_ext_um=0.28, w_ext_um=10.0,
        width=(0.22, 100.0, 0.005), length=(0.28, 4.0, 0.02),
        cap=(0.01, 20.0, 0.01), out="gf180mcu",
        desc="GF180MCU 180nm core 3.3V (nmos_3p3/pmos_3p3, BSIM4 level=54)",
    ),
    "sky130": dict(
        kind="pdk",
        lib="sky130/ngspice/sky130.lib.spice", corner="tt",
        nmos_dev="sky130_fd_pr__nfet_01v8", pmos_dev="sky130_fd_pr__pfet_01v8",
        handles={"nmos": "msky130_fd_pr__nfet_01v8",
                 "pmos": "msky130_fd_pr__pfet_01v8"},
        wl_units="um",
        # Square-law fit at L=0.5um: the square-law fit is degenerate at
        # Lmin=0.15um (130nm short channel; negative-lambda artifacts).
        vdd=1.8, l_ext_um=0.5, w_ext_um=10.0,
        width=(0.42, 100.0, 0.005), length=(0.15, 4.0, 0.01),
        cap=(0.01, 20.0, 0.01), out="sky130",
        desc="SKY130 130nm core 1.8V (sky130_fd_pr__{n,p}fet_01v8, BSIM4)",
    ),
    "45": dict(
        card="ptm_45nm_HP.pm", vdd=1.0, l_ext_um=0.09, w_ext_um=1.0,
        width=(0.10, 100.0, 0.05), length=(0.045, 1.0, 0.005),
        cap=(0.01, 10.0, 0.01),
        desc="PTM 45nm HP (BSIM4 bulk, metal-gate/high-K/strained-Si)",
    ),
}

_UM = 1e-6


class _Model:
    """Per-node SPICE device interface (PTM ``.model`` M-device vs PDK subckt).

    Provides the model-include block, an instance-line builder, and the
    operating-point handle prefix, so the sweep decks below are device-agnostic.
    """

    def __init__(self, cfg: dict):
        self._um = cfg.get("wl_units") == "um"
        if cfg.get("kind") == "pdk":
            inc = f'.include "{_PDK / cfg["design"]}"\n' if cfg.get("design") else ""
            inc += f'.lib "{_PDK / cfg["lib"]}" {cfg.get("corner", "typical")}\n'
            self.include = inc
            self._dev = {"nmos": cfg["nmos_dev"], "pmos": cfg["pmos_dev"]}
            self._x = "x"
            # Subckt-internal BSIM4 instance: "m0" (GF180) unless overridden
            # per polarity via cfg["handles"] (sky130 names it after the cell).
            handles = cfg.get("handles", {})
            self._prefix = {d: f"@m.x1.{handles.get(d, 'm0')}"
                            for d in ("nmos", "pmos")}
        else:
            self.include = f'.include "{_MODELS / cfg["card"]}"\n'
            self._dev = {"nmos": "nmos", "pmos": "pmos"}
            self._x = "M"
            self._prefix = {d: "@m1" for d in ("nmos", "pmos")}

    def prefix(self, dev: str) -> str:
        """Operating-point handle prefix for the ``<x>1`` instance of ``dev``."""
        return self._prefix[dev]

    def inst(self, dev: str, nodes: str, w: float, l: float) -> str:
        """A single sized device instance named ``<x>1`` on ``nodes`` (d g s b).

        ``w``/``l`` are in meters; a ``wl_units="um"`` PDK (sky130, whose lib
        sets ``.option scale=1.0u``) gets bare micron numbers instead.
        """
        if self._um:
            return (f"{self._x}1 {nodes} {self._dev[dev]} "
                    f"w={w / _UM:.6f} l={l / _UM:.6f}")
        return f"{self._x}1 {nodes} {self._dev[dev]} W={w:.6e} L={l:.6e}"


def _run_ngspice(deck: str) -> np.ndarray:
    """Run a deck in ngspice batch mode and return the wrdata table.

    A ``.control``-driven deck writes its result with ``wrdata`` and carries no
    top-level ``.print``/``.plot``, so some ngspice builds emit a "no
    simulations run" note and a non-zero exit even though the run succeeded and
    the file was written.  Success is therefore judged by a readable output
    file, not the exit code; a genuinely failed run leaves no file and raises.
    """
    with tempfile.TemporaryDirectory() as d:
        out = Path(d) / "out.dat"
        sp = Path(d) / "deck.sp"
        sp.write_text(deck.replace("__OUT__", str(out)), encoding="utf-8")
        proc = subprocess.run(
            ["ngspice", "-b", str(sp)], capture_output=True, text=True,
        )
        if not out.exists() or out.stat().st_size == 0:
            raise RuntimeError(
                f"ngspice produced no output (rc={proc.returncode}):\n{proc.stderr}"
            )
        return np.loadtxt(out)


def _transfer(model: _Model, dev: str, vdd: float, w_um: float, l_um: float,
              vsb: float = 0.0):
    """Return (vgs[], id_abs[]) for a Vds=Vdd transfer sweep.

    ``vsb`` (≥ 0) reverse-biases the source-body junction by holding the bulk
    a fixed offset off the source — below it for NMOS, above it for PMOS — so
    fitting ``vth`` at several ``vsb`` maps the body effect. ``vsb=0`` ties the
    bulk to the source and reproduces the plain transfer sweep exactly.
    """
    w, l = w_um * _UM, l_um * _UM
    step = vdd / 400.0
    if dev == "nmos":
        src = (f"Vd d 0 {vdd}\nVg g 0 0\nVb b 0 {-vsb:.6e}\n"
               f"{model.inst('nmos', 'd g 0 b', w, l)}\n")
        sweep = f".dc Vg 0 {vdd} {step:.6e}"
    else:
        src = (f"Vs s 0 {vdd}\nVd d 0 0\nVg g 0 {vdd}\nVb b 0 {vdd + vsb:.6e}\n"
               f"{model.inst('pmos', 'd g s b', w, l)}\n")
        sweep = f".dc Vg {vdd} 0 {-step:.6e}"
    deck = (f"* transfer {dev}\n{model.include}{src}{sweep}\n"
            ".control\nrun\nwrdata __OUT__ i(Vd)\n.endc\n.end\n")
    data = _run_ngspice(deck)
    sweep_v, cur = data[:, 0], np.abs(data[:, 1])
    vgs = sweep_v if dev == "nmos" else (vdd - sweep_v)
    order = np.argsort(vgs)
    return vgs[order], cur[order]


def _output(model: _Model, dev: str, vdd: float, vov: float, w_um: float, l_um: float):
    """Return (vds[], id_abs[]) for a fixed-overdrive output sweep."""
    w, l = w_um * _UM, l_um * _UM
    step = vdd / 400.0
    if dev == "nmos":
        src = f"Vd d 0 0\nVg g 0 {vov:.6e}\n{model.inst('nmos', 'd g 0 0', w, l)}\n"
        sweep = f".dc Vd 0 {vdd} {step:.6e}"
    else:
        src = (f"Vs s 0 {vdd}\nVg g 0 {vdd - vov:.6e}\nVd d 0 {vdd}\n"
               f"{model.inst('pmos', 'd g s s', w, l)}\n")
        sweep = f".dc Vd {vdd} 0 {-step:.6e}"
    deck = (f"* output {dev}\n{model.include}{src}{sweep}\n"
            ".control\nrun\nwrdata __OUT__ i(Vd)\n.endc\n.end\n")
    data = _run_ngspice(deck)
    vds_raw, cur = data[:, 0], np.abs(data[:, 1])
    vds = vds_raw if dev == "nmos" else (vdd - vds_raw)
    order = np.argsort(vds)
    return vds[order], cur[order]


def _fit_transfer(vgs, idr, w_um, l_um):
    """Fit sqrt(Id) vs Vgs in strong inversion -> (vth, mu_cox)."""
    idmax = idr.max()
    # Strong-inversion window: 10%..50% of Id_max (above weak inversion,
    # below heavy velocity-saturation roll-off where the square law breaks).
    mask = (idr > 0.10 * idmax) & (idr < 0.50 * idmax)
    vg, sq = vgs[mask], np.sqrt(idr[mask])
    slope, intercept = np.polyfit(vg, sq, 1)
    vth = -intercept / slope
    mu_cox = 2.0 * slope ** 2 * (l_um / w_um)
    return vth, mu_cox


def _fit_lambda(vds, idr, vdd):
    """Fit Id = Id0*(1+lam*Vds) in deep saturation -> lam (1/V)."""
    mask = vds > 0.5 * vdd
    slope, intercept = np.polyfit(vds[mask], idr[mask], 1)
    return slope / intercept


def _fit_body_effect(vsb: np.ndarray, vth_mag: np.ndarray):
    """Fit |Vth|(Vsb) = |Vth0| + γ(√(2φF+Vsb) − √(2φF)) -> (gamma, two_phi).

    The model is linear in ``γ`` but not in ``2φF``, so we grid-search a
    physical ``2φF`` range and, for each candidate, close γ by least squares
    (through the origin, since ``ΔVth(0) = 0``); the pair with the smallest
    residual wins.  ``vsb[0]`` must be 0 (the |Vth0| reference).
    """
    dvth = vth_mag - vth_mag[0]
    best = None
    for two_phi in np.arange(0.30, 1.20 + 1e-9, 0.005):
        x = np.sqrt(two_phi + vsb) - np.sqrt(two_phi)
        denom = float(np.dot(x, x))
        if denom <= 0.0:
            continue
        gamma = float(np.dot(x, dvth) / denom)
        resid = float(np.sum((dvth - gamma * x) ** 2))
        if best is None or resid < best[0]:
            best = (resid, gamma, float(two_phi))
    _, gamma, two_phi = best
    return max(gamma, 0.0), two_phi


def extract_body_effect(node: str) -> dict:
    """Extract γ / 2φF per polarity from a small reverse-body-bias sweep."""
    cfg = NODES[node]
    model = _Model(cfg)
    vdd, w, l = cfg["vdd"], cfg["w_ext_um"], cfg["l_ext_um"]
    vsb_pts = np.linspace(0.0, min(1.0, 0.6 * vdd), 6)
    be: dict[str, dict] = {}
    for dev in ("nmos", "pmos"):
        vth_mag = []
        for vsb in vsb_pts:
            vgs, idr = _transfer(model, dev, vdd, w, l, float(vsb))
            vth, _ = _fit_transfer(vgs, idr, w, l)
            vth_mag.append(abs(vth))
        gamma, two_phi = _fit_body_effect(vsb_pts, np.asarray(vth_mag))
        be[dev] = dict(gamma=gamma, phi=two_phi)
    return be


#: What each fitted number of an nmos/pmos block is, for its comment.
_DEVICE_COMMENTS = {
    "mu_cox": "A/V²  (effective µ·Cox)",
    "vth": "V",
    "lam": "1/V",
    "gamma": "√V   body-effect coefficient γ (issue #106)",
    "phi": "V    surface potential 2φF",
}


def set_device_values(yml: Path, values: dict[str, dict[str, str]]) -> None:
    """Set numbers in a tech YAML's ``nmos``/``pmos`` blocks and leave every
    other line as it is.

    A key the block has gets its new value in place, its comment kept.  A key
    it lacks is added after its ``lam:`` line, or at the top of a block with no
    ``lam:`` (a PDK node carries no square-law numbers).

    :param yml: the tech YAML; it must have a block for each device.
    :param values: device -> key -> the value as text; the keys are those of
        :data:`_DEVICE_COMMENTS`.
    """
    lines = yml.read_text(encoding="utf-8").splitlines()
    for dev, numbers in values.items():
        start = next(i for i, line in enumerate(lines) if line.startswith(f"{dev}:"))
        # The block runs to the next line that starts a top-level key.
        end = next((i for i in range(start + 1, len(lines))
                    if re.match(r"\w", lines[i])), len(lines))
        at = {line.split(":")[0].strip(): i
              for i, line in enumerate(lines[start:end], start) if ":" in line}
        for key, value in numbers.items():
            if key in at:
                lines[at[key]] = re.sub(r":(\s*)\S+", rf":\g<1>{value}", lines[at[key]], count=1)
        added = [f"  {f'{key}: {value}':<23}# {_DEVICE_COMMENTS[key]}"
                 for key, value in numbers.items() if key not in at]
        after = at.get("lam", start) + 1
        lines[after:after] = added
    yml.write_text("\n".join(lines) + "\n", encoding="utf-8")


def inject_body_effect_yaml(node: str, be: dict) -> None:
    """Add or update ``gamma:``/``phi:`` in each nmos/pmos block of the tech YAML.

    Targets the *real* tech file (``tech_ptm45.yaml`` for PTM nodes,
    ``tech_gf180mcu.yaml`` / ``tech_sky130.yaml`` for the hand-maintained PDK
    nodes); see :func:`set_device_values`.  Like ``inject_gmid_lut_yaml`` this
    is a separate pass, so run it after the base (and ``--gm-id``) extraction.

    :param node: the node, a key of :data:`NODES`.
    :param be: device -> its ``gamma`` and ``phi`` (:func:`extract_body_effect`).
    """
    stem = NODES[node].get("out", f"ptm{node}")
    yml = _CONFIG / f"tech_{stem}.yaml"
    if not yml.exists():
        print(f"  {yml.name} not found; skipping γ/2φF inject")
        return
    set_device_values(yml, {dev: {"gamma": f"{fit['gamma']:.4f}", "phi": f"{fit['phi']:.4f}"}
                            for dev, fit in be.items()})


def extract(node: str) -> dict:
    cfg = NODES[node]
    model = _Model(cfg)
    vdd, w, l = cfg["vdd"], cfg["w_ext_um"], cfg["l_ext_um"]
    res = {}
    for dev in ("nmos", "pmos"):
        vgs, idr = _transfer(model, dev, vdd, w, l)
        vth, mu_cox = _fit_transfer(vgs, idr, w, l)
        vov = min(0.2, 0.4 * vdd)
        vds, ido = _output(model, dev, vdd, abs(vth) + vov, w, l)
        lam = _fit_lambda(vds, ido, vdd)
        res[dev] = dict(
            mu_cox=mu_cox,
            vth=vth if dev == "nmos" else -abs(vth),
            lam=lam,
        )
    return res


def write_yaml(node: str, params: dict) -> Path:
    """Write a PTM node's square-law fit to its tech YAML.

    A node without a file gets a new one, its W/L/cap grid from :data:`NODES`.
    A file that exists gets the fitted numbers and the extraction point only:
    its table names, its other device parameters, its grid and its comments
    come from other passes or were written by hand, so they stay.

    :param node: the node, a key of :data:`NODES` with a model ``card``.
    :param params: device -> its ``mu_cox``, ``vth`` and ``lam``
        (:func:`extract`).
    :returns: the path of the tech YAML.
    """
    cfg = NODES[node]
    fitted = {dev: {"mu_cox": f"{fit['mu_cox']:.6e}", "vth": f"{fit['vth']:.4f}",
                    "lam": f"{fit['lam']:.4f}"} for dev, fit in params.items()}
    point = (f"# Extraction point: Vdd={cfg['vdd']} V, W={cfg['w_ext_um']} um, "
             f"L={cfg['l_ext_um']} um")
    wmin, wmax, wstep = cfg["width"]
    lmin, lmax, lstep = cfg["length"]
    cmin, cmax, cstep = cfg["cap"]
    out = _CONFIG / f"tech_ptm{node}.yaml"
    if out.exists():
        set_device_values(out, fitted)
        out.write_text(re.sub(r"(?m)^# Extraction point:.*$", point,
                              out.read_text(encoding="utf-8")), encoding="utf-8")
        return out
    n, p = fitted["nmos"], fitted["pmos"]
    out.write_text(f"""\
# {cfg['desc']}
# Square-law parameters (mu_cox, vth, lam) EXTRACTED with ngspice from the BSIM4
# card models/{cfg['card']} by scripts/extract_tech.py.
# Source: ASU Predictive Technology Model (PTM), https://ptm.asu.edu
#   W. Zhao, Y. Cao, "New Generation of Predictive Technology Model for
#   Sub-45nm Design Exploration," ISQED 2006.  Mirror: https://mec.umn.edu/ptm
{point}
#   (effective square-law fit; mu_cox/lam are bias/length dependent).
name: ptm{node}_hp
description: "{cfg['desc']}"
spice_model: models/{cfg['card']}   # BSIM4 card for SPICE verification

nmos:
  mu_cox: {n['mu_cox']}   # A/V²  (effective µn·Cox)
  vth: {n['vth']}            # V
  lam: {n['lam']}            # 1/V

pmos:
  mu_cox: {p['mu_cox']}   # A/V²  (effective µp·Cox)
  vth: {p['vth']}           # V
  lam: {p['lam']}            # 1/V

width:
  min: {wmin}
  max: {wmax}
  step: {wstep}

length:
  min: {lmin}
  max: {lmax}
  step: {lstep}

cap:
  min_pf: {cmin}
  max_pf: {cmax}
  step_pf: {cstep}
""", encoding="utf-8")
    return out


# ---------------------------------------------------------------------------
# gm/Id lookup-table characterization
# ---------------------------------------------------------------------------
# The gm/Id sizing path drives geometry from a SPICE-characterized table instead
# of the square law.  For each polarity and channel length we sweep Vgs in
# saturation (Vds = Vdd/2) at a fixed extraction width and read the BSIM4
# operating-point parameters, then invert onto a uniform gm/Id axis.  Two
# correction tables on the same grid then say how gds moves with Vds and how
# large gmbs is at a reverse body bias, for devices that sit far from that
# single sweep point (cascode stacks, issue #273).

# Uniform gm/Id axis (1/V): weak inversion (~24) down to strong inversion (~6).
_GMID_AXIS = np.round(np.arange(6.0, 24.0 + 1e-9, 0.5), 3)

# Bias axes of the two correction tables (fractions of Vdd).  The Vds grid is
# dense near the saturation knee, where gds climbs steeply: a device under a
# cascode sits ~0.1 V above its Vdsat, and there its gds is 4-10x the Vdd/2
# value the main table holds (issue #273).  Both include the reference point
# (Vds = Vdd/2, Vsb = 0) exactly.
_VDS_FRACTIONS = np.concatenate([np.arange(0.03, 0.15, 0.0075),
                                 [0.15, 0.175, 0.2, 0.25, 0.3, 0.4, 0.5,
                                  0.6, 0.75, 0.9]])
_VSB_FRACTIONS = np.array([0.0, 0.05, 0.1, 0.2, 0.3, 0.45, 0.6])


def _gmid_sweep(model: _Model, dev: str, vdd: float, w_um: float, l_um: float):
    """Sweep Vgs at Vds=Vdd/2; return per-point (gm_id, id_w, gm_gds, ft, vdsat, vgs).

    ``id_w`` is Id per µm of width (A/µm); ``vgs`` is the gate-source voltage
    magnitude (positive for both polarities).  All quantities are magnitudes.
    """
    w, l = w_um * _UM, l_um * _UM
    vds = vdd / 2.0
    step = vdd / 400.0
    p = model.prefix(dev)
    fields = f"{p}[id] {p}[gm] {p}[gds] {p}[cgg] {p}[vdsat]"
    saves = f".save {fields}\n"
    if dev == "nmos":
        src = f"Vd d 0 {vds:.6e}\nVg g 0 0\n{model.inst('nmos', 'd g 0 0', w, l)}\n"
        sweep = f".dc Vg 0 {vdd} {step:.6e}"
    else:
        src = (f"Vs s 0 {vdd}\nVd d 0 {vdd - vds:.6e}\nVg g 0 {vdd}\n"
               f"{model.inst('pmos', 'd g s s', w, l)}\n")
        sweep = f".dc Vg {vdd} 0 {-step:.6e}"
    deck = (f"* gmid {dev}\n{model.include}{src}{saves}{sweep}\n"
            f".control\nrun\nwrdata __OUT__ {fields}\n.endc\n.end\n")
    data = _run_ngspice(deck)
    # wrdata writes a scale column before each vector: [vg, id, vg, gm, vg, gds, ...].
    vg = data[:, 0]
    idr = np.abs(data[:, 1])
    gm = np.abs(data[:, 3])
    gds = np.abs(data[:, 5])
    cgg = np.abs(data[:, 7])
    vdsat = np.abs(data[:, 9])
    vgs = vg if dev == "nmos" else (vdd - vg)
    with np.errstate(divide="ignore", invalid="ignore"):
        gm_id = gm / idr
        id_w = idr / w_um
        gm_gds = gm / gds
        ft = gm / (2.0 * np.pi * cgg)
    return gm_id, id_w, gm_gds, ft, vdsat, vgs


def _invert_to_axis(gm_id, fields: dict[str, np.ndarray]) -> dict[str, np.ndarray]:
    """Resample per-point fields onto the uniform gm/Id axis at one L.

    ``gm_id`` decreases as Vgs rises (samples arrive in ascending-Vgs sweep
    order); we keep the finite, in-window samples on the monotone envelope,
    sort ascending, and linearly interpolate (np.interp clamps out-of-range
    axis points to the endpoints).

    The envelope guards against devices whose gm/Id vs Vgs is not single
    valued (sky130's 1.8 V pfet at short L has a subthreshold hump, so one
    gm/Id maps to several Vgs): a sample survives only if it is the maximum of
    everything at higher Vgs, i.e. the branch continuous with strong
    inversion.  For a cleanly decreasing device (GF180, PTM) it keeps every
    sample, leaving those LUTs unchanged.
    """
    g = gm_id
    good = np.isfinite(g)
    for v in fields.values():
        good &= np.isfinite(v)
    good &= (g >= _GMID_AXIS[0] - 2.0) & (g <= _GMID_AXIS[-1] + 4.0)
    g = g[good]
    env = g >= np.maximum.accumulate(g[::-1])[::-1]
    g = g[env]
    order = np.argsort(g)
    g = g[order]
    # Deduplicate equal gm/Id (flat weak-inversion tail) so np.interp is well posed.
    keep = np.concatenate(([True], np.diff(g) > 1e-9))
    g = g[keep]
    out: dict[str, np.ndarray] = {}
    for name, v in fields.items():
        vv = v[good][env][order][keep]
        out[name] = np.interp(_GMID_AXIS, g, vv)
    return out


def _bias_sweep(model: _Model, dev: str, vdd: float, w_um: float, l_um: float,
                vds: float, vsb: float):
    """Sweep Vgs at a fixed ``(vds, vsb)``; return per-point
    ``(id_w, gds/id, gmbs/gm)`` -- all magnitudes, ``vsb`` a reverse bias."""
    w, l = w_um * _UM, l_um * _UM
    step = vdd / 400.0
    p = model.prefix(dev)
    fields = f"{p}[id] {p}[gm] {p}[gds] {p}[gmbs]"
    if dev == "nmos":
        src = (f"Vd d 0 {vds:.6e}\nVg g 0 0\nVb b 0 {-vsb:.6e}\n"
               f"{model.inst('nmos', 'd g 0 b', w, l)}\n")
        sweep = f".dc Vg 0 {vdd} {step:.6e}"
    else:
        src = (f"Vs s 0 {vdd}\nVd d 0 {vdd - vds:.6e}\nVg g 0 {vdd}\n"
               f"Vb b 0 {vdd + vsb:.6e}\n{model.inst('pmos', 'd g s b', w, l)}\n")
        sweep = f".dc Vg {vdd} 0 {-step:.6e}"
    deck = (f"* bias {dev}\n{model.include}{src}.save {fields}\n{sweep}\n"
            f".control\nrun\nwrdata __OUT__ {fields}\n.endc\n.end\n")
    data = _run_ngspice(deck)
    idr, gm = np.abs(data[:, 1]), np.abs(data[:, 3])
    gds, gmbs = np.abs(data[:, 5]), np.abs(data[:, 7])
    with np.errstate(divide="ignore", invalid="ignore"):
        return idr / w_um, gds / idr, gmbs / gm


def _at_density(id_w_row: np.ndarray, id_w: np.ndarray, field: np.ndarray) -> np.ndarray:
    """``field`` of one sweep read at each of ``id_w_row``'s current densities.

    The device in a circuit carries a fixed current, so a bias change is
    compared at equal ``Id/W`` (interpolated in ``log Id/W``, which rises
    monotonically with Vgs), not at equal Vgs.
    """
    ok = (id_w > 0) & np.isfinite(field)
    x = np.log(id_w[ok])
    order = np.argsort(x)
    return np.interp(np.log(id_w_row), x[order], field[ok][order])


def _bias_tables(model: _Model, dev: str, vdd: float, w_um: float,
                 l_axis: np.ndarray, id_w: np.ndarray) -> dict[str, np.ndarray]:
    """The Vds and Vsb correction tables for one polarity (issue #273).

    ``gds_scale`` (``n_vds × n_L × n_gmid``) is gds at each ``vds_axis`` point
    over gds at the main table's Vds = Vdd/2, at equal current density
    (``id_w``, the main table's ``n_L × n_gmid`` grid), so it is exactly 1 at
    the reference.  ``gmb_gm`` (``n_vsb × n_L × n_gmid``) is ``gmbs/gm`` at
    each ``vsb_axis`` reverse body bias, Vds = Vdd/2 -- the body
    transconductance a cascode's source swing adds to its ``gm``.
    """
    vds_axis, vsb_axis = vdd * _VDS_FRACTIONS, vdd * _VSB_FRACTIONS
    scale = np.empty((vds_axis.size,) + id_w.shape)
    gmb = np.empty((vsb_axis.size,) + id_w.shape)
    for j, l_um in enumerate(l_axis):
        ref_w, ref_gds, _ = _bias_sweep(model, dev, vdd, w_um, float(l_um), vdd / 2, 0.0)
        ref = _at_density(id_w[j], ref_w, ref_gds)
        for k, vds in enumerate(vds_axis):
            sw, sg, _ = _bias_sweep(model, dev, vdd, w_um, float(l_um), float(vds), 0.0)
            scale[k, j] = _at_density(id_w[j], sw, sg) / ref
        for k, vsb in enumerate(vsb_axis):
            sw, _, se = _bias_sweep(model, dev, vdd, w_um, float(l_um), vdd / 2, float(vsb))
            gmb[k, j] = _at_density(id_w[j], sw, se)
    return {"gds_scale": scale, "gmb_gm": gmb}


def extract_gmid(node: str) -> dict:
    """Build the gm/Id LUT arrays for one node (both polarities)."""
    cfg = NODES[node]
    model = _Model(cfg)
    vdd, w = cfg["vdd"], cfg["w_ext_um"]
    lmin, lmax, lstep = cfg["length"]
    # ~10 log-spaced lengths from L_min to L_max, snapped to the length grid.
    raw = np.geomspace(lmin, lmax, 10)
    l_axis = np.unique(np.round(np.round(raw / lstep) * lstep, 6))
    data: dict[str, np.ndarray] = {"gm_id_axis": _GMID_AXIS, "l_axis": l_axis,
                                   "vds_axis": vdd * _VDS_FRACTIONS,
                                   "vsb_axis": vdd * _VSB_FRACTIONS}
    for dev in ("nmos", "pmos"):
        cube = {k: [] for k in ("id_w", "gm_gds", "ft", "vdsat", "vgs")}
        for l_um in l_axis:
            gm_id, id_w, gm_gds, ft, vdsat, vgs = _gmid_sweep(model, dev, vdd, w, float(l_um))
            row = _invert_to_axis(
                gm_id,
                {"id_w": id_w, "gm_gds": gm_gds, "ft": ft, "vdsat": vdsat, "vgs": vgs},
            )
            for k in cube:
                cube[k].append(row[k])
        for k, rows in cube.items():
            data[f"{dev}_{k}"] = np.asarray(rows)  # shape (n_L, n_gmid)
        for k, grid in _bias_tables(model, dev, vdd, w, l_axis,
                                    data[f"{dev}_id_w"]).items():
            data[f"{dev}_{k}"] = grid
    return data


def _gmid_npz(node: str) -> Path:
    """Where a node's gm/Id LUT lives."""
    return _MODELS / f"{NODES[node].get('out', f'ptm{node}')}_gmid.npz"


def write_npz(node: str, data: dict) -> Path:
    out = _gmid_npz(node)
    np.savez(out, **data)
    return out


# ---------------------------------------------------------------------------
# Gate capacitances: Cgs and Cgd by a small AC signal (issue #459).
#
# The gm/Id sweep reads the device's operating-point ``cgg``, which is the
# intrinsic gate charge's derivative: it leaves out the gate-source and
# gate-drain overlap capacitances, about half of a minimum-length device's
# gate capacitance.  An AC measurement sees all of it.
# ---------------------------------------------------------------------------
#: Gate biases one AC deck measures, spread over 0..Vdd, and its frequency in
#: Hz: far below any device's fT, so the gate current is the capacitance's.
_CAP_BIASES, _CAP_FREQ_HZ = 51, 1e6


def _gate_current(model: _Model, dev: str, vdd: float, w_um: float, l_um: float,
                  vgs: np.ndarray, drive: str) -> np.ndarray:
    """The gate current per volt of a small AC signal, as a capacitance.

    One deck holds one device per gate bias, all at ``Vds = Vdd/2`` with the
    source and the bulk tied.  The AC signal is on every gate (``drive =
    "gate"``), which reads the whole gate capacitance ``Cgg``, or on the
    shared drain (``drive = "drain"``), which reads ``Cgd``.

    :param model: the node's SPICE device interface.
    :param dev: ``"nmos"`` or ``"pmos"``.
    :param vdd: the supply in V.
    :param w_um: each device's width in µm.
    :param l_um: each device's length in µm.
    :param vgs: the gate-source voltage magnitudes to measure at, in V.
    :param drive: ``"gate"`` or ``"drain"``.
    :returns: the capacitance in F per µm of width, one per gate bias.
    """
    w, l = w_um * _UM, l_um * _UM
    gate_ac, drain_ac = (" ac 1", "") if drive == "gate" else ("", " ac 1")
    lines, probes = [], []
    for k, v in enumerate(vgs):
        nodes = f"d g{k} 0 0" if dev == "nmos" else f"d g{k} s s"
        # _Model.inst names its instance "<x>1"; each device here needs its own.
        inst = model.inst(dev, nodes, w, l).replace(f"{model._x}1 ", f"{model._x}{k + 1} ", 1)
        vg = v if dev == "nmos" else vdd - v
        lines += [f"Vg{k} g{k} 0 dc {vg:.6e}{gate_ac}", inst]
        probes.append(f"i(Vg{k})")
    supply = f"Vs s 0 {vdd}\n" if dev == "pmos" else ""
    deck = (f"* gate capacitance {dev}\n{model.include}{supply}"
            f"Vd d 0 dc {vdd / 2.0:.6e}{drain_ac}\n" + "\n".join(lines) + "\n"
            f".control\nac lin 1 {_CAP_FREQ_HZ} {_CAP_FREQ_HZ}\n"
            f"wrdata __OUT__ {' '.join(probes)}\n.endc\n.end\n")
    # wrdata writes, per vector: the frequency, the real part, the imaginary part.
    row = np.atleast_2d(_run_ngspice(deck))[0]
    return np.abs(row[2::3]) / (2.0 * np.pi * _CAP_FREQ_HZ) / w_um


def extract_gate_caps(node: str) -> dict:
    """Measure ``Cgs`` and ``Cgd`` on a node's gm/Id LUT grid.

    ``Cgd`` is the gate current per volt on the drain, and ``Cgs`` the rest
    of the gate's capacitance: what a volt on the gate draws, less ``Cgd``.
    With the source and the bulk tied it is the gate's capacitance to both.

    :param node: the node's key in :data:`NODES`; its gm/Id LUT must exist.
    :returns: ``{"<dev>_cgs_w", "<dev>_cgd_w"}``, each in F/µm and shaped
        ``(n_L, n_gmid)`` like the LUT's other fields.
    """
    cfg = NODES[node]
    model = _Model(cfg)
    vdd, w = cfg["vdd"], cfg["w_ext_um"]
    l_axis = np.load(_gmid_npz(node))["l_axis"]
    vgs = np.linspace(0.0, vdd, _CAP_BIASES)
    data: dict[str, np.ndarray] = {}
    for dev in ("nmos", "pmos"):
        rows: dict[str, list] = {"cgs_w": [], "cgd_w": []}
        for l_um in l_axis:
            cgg = _gate_current(model, dev, vdd, w, float(l_um), vgs, "gate")
            cgd = _gate_current(model, dev, vdd, w, float(l_um), vgs, "drain")
            # Onto the gm/Id axis, through the DC sweep's own Vgs -> gm/Id.
            gm_id, *_rest, sweep_vgs = _gmid_sweep(model, dev, vdd, w, float(l_um))
            on_axis = _invert_to_axis(gm_id, {
                "cgs_w": np.interp(sweep_vgs, vgs, cgg - cgd),
                "cgd_w": np.interp(sweep_vgs, vgs, cgd)})
            for name in rows:
                rows[name].append(on_axis[name])
        for name, grid in rows.items():
            data[f"{dev}_{name}"] = np.asarray(grid)
    return data


def inject_gmid_lut_yaml(node: str, npz_name: str) -> None:
    """Add/update a ``gmid_lut:`` line in the node's tech YAML (after spice_model)."""
    yml = _CONFIG / f"tech_ptm{node}.yaml"
    if not yml.exists():
        return
    lines = yml.read_text(encoding="utf-8").splitlines(keepends=True)
    rel = f"models/{npz_name}"
    if any(l.lstrip().startswith("gmid_lut:") for l in lines):
        lines = [
            (f"gmid_lut: {rel}   # gm/Id LUT for the procedural PTM sizer\n"
             if l.lstrip().startswith("gmid_lut:") else l)
            for l in lines
        ]
    else:
        idx = next((i for i, l in enumerate(lines)
                    if l.lstrip().startswith("spice_model:")), None)
        new = f"gmid_lut: {rel}   # gm/Id LUT for the procedural PTM sizer\n"
        if idx is not None:
            lines.insert(idx + 1, new)
        else:
            lines.append(new)
    yml.write_text("".join(lines), encoding="utf-8")


# Points per axis of the I–V table, from 0 to Vdd inclusive: 0.05 V steps at
# 3.3 V (0.027 V at sky130's 1.8 V), fine enough for a switch's small-Vds slope and the square-law bend.
_IV_POINTS = 67
# Lengths of the I–V table, log-spaced from L_min to L_max: twice the gm/Id
# table's, because near threshold the current moves fast with L at short
# channels (the threshold itself does), and a VCO's starving device sits there.
_IV_LENGTHS = 20


def _iv_sweep(model: _Model, dev: str, vdd: float, w_um: float, l_um: float,
              axis: np.ndarray) -> np.ndarray:
    """``Id/W`` over the ``axis`` × ``axis`` grid of ``(|Vgs|, |Vds|)`` at one L.

    One nested DC sweep: the drain inside, the gate outside.  The source and
    body sit on the source rail (ground for NMOS, Vdd for PMOS).

    :returns: A/µm magnitudes, shaped ``(n_vgs, n_vds)``.
    """
    w, l = w_um * _UM, l_um * _UM
    step = float(axis[1] - axis[0])
    # Each sweep stops half a step past its last point: ngspice adds the step
    # up, and a step that is not a round number (1.8 V / 66) would otherwise
    # end a hair short of the rail and drop the last point.
    if dev == "nmos":
        src = f"Vd d 0 0\nVg g 0 0\n{model.inst('nmos', 'd g 0 0', w, l)}\n"
        stop = vdd + step / 2
        sweep = f".dc Vd 0 {stop:.6e} {step:.6e} Vg 0 {stop:.6e} {step:.6e}"
    else:
        src = (f"Vs s 0 {vdd}\nVd d 0 {vdd}\nVg g 0 {vdd}\n"
               f"{model.inst('pmos', 'd g s s', w, l)}\n")
        stop = -step / 2
        sweep = f".dc Vd {vdd} {stop:.6e} {-step:.6e} Vg {vdd} {stop:.6e} {-step:.6e}"
    deck = (f"* iv {dev}\n{model.include}{src}{sweep}\n"
            ".control\nrun\nwrdata __OUT__ i(Vd)\n.endc\n.end\n")
    data = _run_ngspice(deck)
    n = axis.size
    if data.shape[0] != n * n:
        raise RuntimeError(f"I–V sweep returned {data.shape[0]} points, not {n * n}")
    # The drain is the inner sweep, so rows run Vds fastest within each Vgs.
    return np.abs(data[:, 1]).reshape(n, n) / w_um


def extract_iv(node: str) -> dict:
    """Build the I–V table arrays for one node (both polarities), stored as
    float32: the table holds about 180,000 points per polarity."""
    cfg = NODES[node]
    model = _Model(cfg)
    vdd, w = cfg["vdd"], cfg["w_ext_um"]
    lmin, lmax, lstep = cfg["length"]
    raw = np.geomspace(lmin, lmax, _IV_LENGTHS)
    l_axis = np.unique(np.round(np.round(raw / lstep) * lstep, 6))
    axis = np.linspace(0.0, vdd, _IV_POINTS)
    data: dict[str, np.ndarray] = {"l_axis": l_axis, "vgs_axis": axis, "vds_axis": axis}
    for dev in ("nmos", "pmos"):
        data[f"{dev}_id_w"] = np.asarray(
            [_iv_sweep(model, dev, vdd, w, float(l_um), axis) for l_um in l_axis],
            dtype=np.float32)
    return data


# The PNP table's axes.  Emitter current per unit device: 10 nA to 1 mA, eight
# points a decade; the voltage is close to a straight line over log current,
# so the reader interpolates in it.  Temperature in °C, every 5 °C over the
# range a reference is specified for, and a little beyond.
_BJT_CURRENTS = np.geomspace(1e-8, 1e-3, 41)
_BJT_TEMPS = np.arange(-55.0, 150.0 + 1e-9, 5.0)
# ngspice's default tolerances leave a diode's voltage up to a few tenths of a
# millivolt off, and by an amount that depends on the sweep's step.  A
# reference's whole drift over temperature is a few millivolts, so the table
# is solved tightly.
_BJT_OPTIONS = ".options reltol=1e-6 vntol=1e-9 abstol=1e-15\n"


def extract_bjt(node: str) -> dict:
    """Build the PNP table arrays for one node: the emitter-base voltage of
    its unit PNP, diode-connected (base and collector on ground), at each
    emitter current and temperature.

    One temperature sweep per current, the current pushed into the emitter.

    :param node: the node, a key of :data:`NODES`; it must name a ``pnp_dev``.
    :returns: ``i_axis`` in A, ``temp_axis`` in °C and ``pnp_veb`` in V,
        shaped ``(n_i, n_temp)``.
    :raises ValueError: when the node names no PNP.
    """
    cfg = NODES[node]
    if "pnp_dev" not in cfg:
        raise ValueError(f"node '{node}' names no PNP (pnp_dev)")
    include = (_Model(cfg).include
               + f'.lib "{_PDK / cfg["lib"]}" {cfg["bjt_section"]}\n')
    step = float(_BJT_TEMPS[1] - _BJT_TEMPS[0])
    veb = []
    for current in _BJT_CURRENTS:
        deck = (f"* pnp veb\n{include}{_BJT_OPTIONS}Ie 0 e dc {current:.6e}\n"
                f"x1 0 0 e {cfg['pnp_dev']}\n"
                f".control\ndc temp {_BJT_TEMPS[0]} {_BJT_TEMPS[-1] + step / 2} {step}\n"
                "wrdata __OUT__ v(e)\n.endc\n.end\n")
        data = _run_ngspice(deck)
        if data.shape[0] != _BJT_TEMPS.size:
            raise RuntimeError(f"PNP sweep returned {data.shape[0]} points, "
                               f"not {_BJT_TEMPS.size}")
        veb.append(data[:, 1])
    return {"i_axis": _BJT_CURRENTS, "temp_axis": _BJT_TEMPS, "pnp_veb": np.asarray(veb)}


def inject_tech_yaml_key(node: str, key: str, rel: str, comment: str) -> None:
    """Add or update a ``key: rel`` line in the node's tech YAML, after the
    ``gmid_lut:`` line (or at the end).

    :param node: the node, a key of :data:`NODES`.
    :param key: the YAML key, e.g. ``"iv_table"``.
    :param rel: its value, a path relative to the config directory.
    :param comment: the trailing comment.
    """
    yml = _CONFIG / f"tech_{NODES[node].get('out', f'ptm{node}')}.yaml"
    if not yml.exists():
        return
    new = f"{key}: {rel}   # {comment}\n"
    lines = yml.read_text(encoding="utf-8").splitlines(keepends=True)
    at = next((i for i, l in enumerate(lines) if l.lstrip().startswith(f"{key}:")), None)
    if at is not None:
        lines[at] = new
    else:
        after = next((i for i, l in enumerate(lines)
                      if l.lstrip().startswith("gmid_lut:")), None)
        lines.insert(after + 1 if after is not None else len(lines), new)
    yml.write_text("".join(lines), encoding="utf-8")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--node", choices=sorted(NODES), help="One node (default: all)")
    ap.add_argument("--gm-id", action="store_true",
                    help="Characterize the gm/Id LUT (write *_gmid.npz + YAML gmid_lut:) "
                         "instead of the square-law fit.")
    ap.add_argument("--gate-caps", action="store_true",
                    help="Measure Cgs and Cgd by a small AC signal and add them to the "
                         "node's existing gm/Id LUT (issue #459). Separate pass; run "
                         "after --gm-id.")
    ap.add_argument("--body-effect", action="store_true",
                    help="Extract γ/2φF from a reverse-body-bias sweep and inject "
                         "gamma:/phi: into the tech YAML (issue #106). Separate pass; "
                         "run after the base extraction.")
    ap.add_argument("--bjt", action="store_true",
                    help="Tabulate the unit PNP (write *_bjt.npz + YAML bjt_table:): "
                         "its emitter-base voltage over current × temperature "
                         "(issue #496).  Only for a node that names a PNP.")
    ap.add_argument("--iv", action="store_true",
                    help="Tabulate the large-signal I–V table (write *_iv.npz + YAML "
                         "iv_table:): Id/W over Vgs × Vds per length (issue #415).")
    args = ap.parse_args()
    nodes = [args.node] if args.node else sorted(NODES)
    if args.bjt:
        for node in nodes:
            if "pnp_dev" not in NODES[node]:
                continue
            data = extract_bjt(node)
            out = _MODELS / f"{NODES[node]['out']}_bjt.npz"
            np.savez_compressed(out, **data)
            inject_tech_yaml_key(node, "bjt_table", f"models/{out.name}",
                                 "unit PNP: emitter-base voltage over current × temperature")
            room = int(np.argmin(np.abs(_BJT_TEMPS - 25.0)))
            mid = int(np.argmin(np.abs(_BJT_CURRENTS - 1e-5)))
            print(f"{node} PNP table: {data['i_axis'].size} currents × "
                  f"{data['temp_axis'].size} temperatures, "
                  f"{data['pnp_veb'][mid, room] * 1e3:.1f} mV at 10 µA and 25 °C"
                  f"  ->  {out.name}")
        return
    if args.iv:
        for node in nodes:
            data = extract_iv(node)
            out = _MODELS / f"{NODES[node].get('out', f'ptm{node}')}_iv.npz"
            np.savez_compressed(out, **data)
            inject_tech_yaml_key(node, "iv_table", f"models/{out.name}",
                                 "large-signal I–V table (switches, strong inversion)")
            print(f"{node} I–V table: {data['l_axis'].size} lengths × "
                  f"{data['vgs_axis'].size}² bias points  ->  {out.name}")
        return
    if args.gate_caps:
        for node in nodes:
            caps = extract_gate_caps(node)
            path = _gmid_npz(node)
            np.savez(path, **{**np.load(path), **caps})
            mid = caps["nmos_cgd_w"].shape[1] // 2
            print(f"{node} gate capacitances: nmos Cgs {caps['nmos_cgs_w'][0, mid] * 1e15:.2f} "
                  f"Cgd {caps['nmos_cgd_w'][0, mid] * 1e15:.2f} fF/µm at the shortest "
                  f"length  ->  {path.name}")
        return
    if args.body_effect:
        for node in nodes:
            be = extract_body_effect(node)
            inject_body_effect_yaml(node, be)
            n, p = be["nmos"], be["pmos"]
            print(f"{node} body effect: nmos γ={n['gamma']:.4f} 2φF={n['phi']:.4f} | "
                  f"pmos γ={p['gamma']:.4f} 2φF={p['phi']:.4f}")
        return
    if args.gm_id:
        for node in nodes:
            data = extract_gmid(node)
            path = write_npz(node, data)
            inject_gmid_lut_yaml(node, path.name)
            ax = data["gm_id_axis"]
            print(f"{node}nm gm/Id LUT: {data['l_axis'].size} lengths × "
                  f"{ax.size} gm/Id points [{ax[0]}..{ax[-1]}/V]  ->  {path.name}")
        return
    # The square-law fit is for the PTM nodes: a PDK node has no model card and
    # sizes from its gm/Id table alone.
    if args.node and "card" not in NODES[args.node]:
        ap.error(f"{args.node} has no square-law fit; name a pass, e.g. --gm-id")
    for node in (n for n in nodes if "card" in NODES[n]):
        params = extract(node)
        path = write_yaml(node, params)
        n, p = params["nmos"], params["pmos"]
        print(f"{node}nm: nmos µCox={n['mu_cox']:.3e} vth={n['vth']:.3f} "
              f"lam={n['lam']:.3f} | pmos µCox={p['mu_cox']:.3e} "
              f"vth={p['vth']:.3f} lam={p['lam']:.3f}  ->  {path.name}")


if __name__ == "__main__":
    main()
